"""Stop-to-stop eco-driving controls and forward vehicle simulation."""
from __future__ import annotations

from dataclasses import dataclass
from math import atan, cos, sin

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.optimize import brentq

from engine.drive import GRAVITY, Vehicle, wheel_demand


class Input(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")


class Leg(Input):
    distance_m: float = Field(gt=0, le=25_000)
    drive_s: int = Field(ge=10, le=900)
    dwell_s: int = Field(default=10, ge=0, le=300)
    grade_pct: float = Field(default=0, ge=-15, le=15)
    speed_limit_kmh: float = Field(default=50, gt=0, le=100)
    passenger_mass_kg: float | None = Field(default=None, ge=0, le=9000)
    doors_open_in_dwell: bool = True
    recorded_speed_kmh: list[float] | None = Field(default=None, max_length=901)

    @model_validator(mode="after")
    def check_recording(self):
        speed = self.recorded_speed_kmh
        if speed is not None:
            if len(speed) != self.drive_s + 1 or speed[0] != 0 or speed[-1] != 0 or min(speed) < 0:
                raise ValueError("Recorded speeds need one sample per second, including zero at both stops.")
            distance = sum(speed) / 3.6
            if abs(distance - self.distance_m) > max(1, self.distance_m * 0.005):
                raise ValueError("Recorded speed integral must match the leg distance within 1 m or 0.5%.")
        return self


class Route(Input):
    legs: list[Leg] = Field(min_length=1, max_length=24)
    repetitions: int = Field(default=1, ge=1, le=400)
    ambient_c: float = Field(default=32, ge=-10, le=50)
    vehicle: Vehicle = Field(default_factory=Vehicle)

    @property
    def seconds(self) -> int:
        return self.repetitions * sum(leg.drive_s + leg.dwell_s for leg in self.legs)

    @property
    def km(self) -> float:
        return self.repetitions * sum(leg.distance_m for leg in self.legs) / 1000

    @model_validator(mode="after")
    def check_route(self):
        if self.seconds > 50_000 or self.km > 700:
            raise ValueError("Use a duty of up to 50,000 seconds and 700 km.")
        if any(leg.recorded_speed_kmh is not None for leg in self.legs) and not all(
            leg.recorded_speed_kmh is not None for leg in self.legs
        ):
            raise ValueError("Supply a recording for every leg to use recorded-driver replay.")
        return self


class Limits(Input):
    acceleration_mps2: float = Field(default=1.25, gt=0, le=4)
    braking_mps2: float = Field(default=1.35, gt=0, le=5)
    jerk_mps3: float = Field(default=0.65, gt=0, le=5)
    motor_kw: float = Field(default=250, gt=0, le=750)
    discharge_kw: float = Field(default=275, gt=0, le=1000)
    regen_kw: float = Field(default=115, ge=0, le=500)
    replacement_reserve_pct: float = Field(default=20, ge=0, le=100)


class Segment(BaseModel):
    leg: int
    repetition: int
    arrival_s: int
    distance_m: float
    peak_kmh: float
    peak_accel_mps2: float
    peak_brake_mps2: float
    peak_jerk_mps3: float
    coast_start_m: float | None
    coast_seconds: float
    brake_start_m: float
    motor_kw: float
    discharge_kw: float
    charge_kw: float
    motor_loss_kwh: float
    inverter_loss_kwh: float
    gearbox_loss_kwh: float
    friction_kwh: float
    regenerative_kwh: float
    hvac_kwh: float
    battery_kwh: float
    minimum_soc_pct: float = 0
    speed_kmh: list[float]


@dataclass(frozen=True)
class Motion:
    speed: np.ndarray
    coast_start: int
    brake_start: int


@dataclass(frozen=True)
class Arc:
    """A feasible speed trajectory between two successive stop distances."""
    power: np.ndarray
    segment: Segment


def leg_vehicle(route: Route, leg: Leg) -> Vehicle:
    if leg.passenger_mass_kg is None:
        return route.vehicle
    return route.vehicle.model_copy(update={"passenger_mass_kg": leg.passenger_mass_kg})


def motion(leg: Leg, vehicle: Vehicle, accel_s: int, brake_s: int, coast_s: int = 0) -> Motion | None:
    """Solve speed for the stop separation at the scheduled arrival time."""
    brake = leg.drive_s - brake_s
    coast = brake - coast_s
    if coast < accel_s:
        return None
    blend_up = (1 - np.cos(np.pi * np.arange(accel_s + 1) / accel_s)) / 2
    blend_down = (1 + np.cos(np.pi * np.arange(1, brake_s + 1) / brake_s)) / 2
    angle = atan(leg.grade_pct / 100)
    road = GRAVITY * (sin(angle) + vehicle.rolling_coefficient * cos(angle))
    drag = 0.5 * vehicle.air_density_kg_m3 * vehicle.drag_area_m2 / (vehicle.curb_mass_kg + vehicle.passenger_mass_kg)

    def profile(peak):
        speed = peak * blend_up
        free = [peak]
        for _ in range(coast_s):
            v = free[-1]
            mid = max(0, v - 0.5 * (road + drag * v * v))
            free.append(max(0, v - road - drag * mid * mid))
        return np.r_[speed, np.full(coast - accel_s, peak), free[1:], free[-1] * blend_down]

    cap = leg.speed_limit_kmh / 3.6
    if profile(cap).sum() < leg.distance_m or profile(0).sum() >= leg.distance_m:
        return None
    peak = brentq(lambda v: profile(v).sum() - leg.distance_m, 0, cap)
    speed = profile(peak)
    if np.any(speed[coast:brake + 1] <= 0):
        return None
    return Motion(speed, coast, brake)


def drivetrain(wheel, speed, vehicle: Vehicle, limits: Limits, regeneration: float):
    """Illustrative loss map. Wheel force scales with shaft torque at fixed gearing."""
    traction, braking = np.maximum(wheel, 0), np.maximum(-wheel, 0)
    moving = speed > 0.05
    gear_efficiency = 0.97
    motor_drive = traction / gear_efficiency
    force_kn = np.divide(np.abs(wheel), speed, out=np.zeros_like(wheel), where=moving)
    copper = 0.035 * force_kn**2 + vehicle.drive_loss_at_100_kw * (traction / 100)**2
    iron = 0.45 * (speed / 12)**2
    motor_loss = np.where(traction > 0, copper + iron + motor_drive * (1 / vehicle.drive_efficiency - 1) * 0.55, 0)
    inverter_loss = np.where(traction > 0, 0.25 + 0.025 * (motor_drive + motor_loss), 0)
    coast_loss = np.where(moving & (traction == 0), iron * 0.25, 0)
    regen_eff = vehicle.regen_efficiency * (0.35 + 0.65 * np.minimum(speed / 5, 1))
    recovered = np.minimum.reduce([braking * regen_eff * regeneration, np.full_like(wheel, limits.regen_kw),
                                   np.full_like(wheel, vehicle.regen_limit_kw), limits.motor_kw * regen_eff])
    regen_wheel = recovered / regen_eff
    regen_gear_loss = regen_wheel * (1 - gear_efficiency)
    regen_inverter_loss = recovered * 0.025
    regen_motor_loss = regen_wheel - recovered - regen_gear_loss - regen_inverter_loss
    power = motor_drive + motor_loss + inverter_loss + coast_loss - recovered
    shaft = np.maximum(motor_drive, regen_wheel * gear_efficiency)
    return (power, shaft, motor_loss + regen_motor_loss + coast_loss, inverter_loss + regen_inverter_loss,
            motor_drive - traction + regen_gear_loss, braking - regen_wheel, recovered)


def cabin(route: Route, setpoint_c: float, precool_minutes: int) -> tuple[list[np.ndarray], np.ndarray, float]:
    """One-node cabin heat balance. A plugged-in HVAC unit draws grid power directly."""
    air = route.ambient_c
    temperature = air
    max_cabin = -np.inf
    thermal_mass_kj_per_c, cop, max_kw = 2600.0, 2.6, 18.0

    def step(mass, doors, target):
        nonlocal temperature
        conductance = 0.75 + 2.6 * doors
        heat_kw = conductance * (air - temperature) + 0.0014 * mass + 2
        cooling = min(max_kw, max(0, (heat_kw + 1.7 * (temperature - target)) / cop))
        heating = min(max_kw, max(0, (-heat_kw + 1.7 * (18 - temperature)) / cop)) if air < 18 else 0
        temperature += (heat_kw + (heating - cooling) * cop) / thermal_mass_kj_per_c
        return cooling + heating

    grid_kw = np.fromiter((step(0, False, setpoint_c - 1.5) for _ in range(60 * precool_minutes)), dtype=float)
    chunks = []
    for _ in range(route.repetitions):
        for leg in route.legs:
            mass = leg_vehicle(route, leg).passenger_mass_kg
            power = np.empty(leg.drive_s + leg.dwell_s)
            for second in range(len(power)):
                power[second] = step(mass, second >= leg.drive_s and leg.doors_open_in_dwell, setpoint_c)
                max_cabin = max(temperature, max_cabin)
            chunks.append(power)
    return chunks, grid_kw, max_cabin


def make_arc(leg: Leg, vehicle: Vehicle, limits: Limits, run: Motion, strength: float,
             enforce: bool = True) -> Arc | None:
    speed = np.r_[run.speed, np.zeros(leg.dwell_s)]
    accel = np.diff(speed)
    jerk = np.diff(np.r_[0, accel, 0])
    _, distance, wheel = wheel_demand(np.arange(len(speed)), speed * 3.6, np.full(len(speed), leg.grade_pct), vehicle)
    motor, shaft, copper, inverter, gear, friction, recovered = drivetrain(wheel, (speed[1:] + speed[:-1]) / 2,
                                                                           vehicle, limits, strength)
    power = motor + vehicle.auxiliary_kw
    peak_speed, a, b, j = speed.max() * 3.6, accel.max(), -accel.min(), np.abs(jerk).max()
    if enforce and (
        peak_speed > leg.speed_limit_kmh + 1e-7 or a > limits.acceleration_mps2 or b > limits.braking_mps2
        or j > limits.jerk_mps3 or shaft.max() > limits.motor_kw or power.max() > limits.discharge_kw
    ):
        return None
    segment = Segment(
        leg=0, repetition=0, arrival_s=0, distance_m=float(distance.sum()), peak_kmh=peak_speed,
        peak_accel_mps2=a, peak_brake_mps2=b, peak_jerk_mps3=j,
        coast_start_m=float(distance[:run.coast_start].sum()) if run.coast_start < run.brake_start else None,
        coast_seconds=run.brake_start - run.coast_start, brake_start_m=float(distance[:run.brake_start].sum()),
        motor_kw=float(shaft.max()), discharge_kw=float(power.max()), charge_kw=float(max(0, -power.min())),
        motor_loss_kwh=float(copper.sum() / 3600), inverter_loss_kwh=float(inverter.sum() / 3600),
        gearbox_loss_kwh=float(gear.sum() / 3600), friction_kwh=float(friction.sum() / 3600),
        regenerative_kwh=float(recovered.sum() / 3600), hvac_kwh=0, battery_kwh=float(power.sum() / 3600),
        speed_kmh=(speed[:leg.drive_s + 1] * 3.6).round(4).tolist(),
    )
    return Arc(power, segment)


def add_hvac(arc: Arc, hvac) -> Arc:
    power = arc.power + hvac
    segment = arc.segment.model_copy(update={
        "hvac_kwh": float(hvac.sum() / 3600), "battery_kwh": float(power.sum() / 3600),
        "discharge_kw": float(power.max()), "charge_kw": float(max(0, -power.min())),
    })
    return Arc(power, segment)


def controls(leg: Leg, vehicle: Vehicle, limits: Limits, strength: float, mode: str) -> list[Arc]:
    if mode == "recorded":
        speed = np.asarray(leg.recorded_speed_kmh) / 3.6
        slowing = np.flatnonzero(np.diff(speed) < 0)
        brake = int(slowing[0]) if len(slowing) else leg.drive_s
        return [make_arc(leg, vehicle, limits, Motion(speed, brake, brake), strength, enforce=False)]
    n = leg.drive_s
    if mode == "baseline":
        target = max(3, round(n * 0.31))
        ramps = sorted(range(3, n // 2 + 1), key=lambda ramp: (abs(ramp - target), ramp))
        templates = [(ramp, ramp, 0) for ramp in ramps]
    elif mode == "constant":
        templates = [(k, k, 0) for k in range(2, n // 2 + 1)]
    else:
        ramps = sorted({max(3, round(n * f)) for f in (0.17, 0.23, 0.28, 0.34, 0.4, 0.46)})
        templates = [(a, b, c) for a in ramps for b in ramps for c in {0, round(n * 0.09), round(n * 0.18)}]
    arcs = []
    for a, b, c in templates:
        run = motion(leg, vehicle, a, b, c)
        if run is not None:
            arc = make_arc(leg, vehicle, limits, run, strength)
            if arc is not None:
                arcs.append(arc)
                if mode in ("baseline", "constant"):
                    break
    return arcs

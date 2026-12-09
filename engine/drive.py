"""Phase 1 drive replay at the battery terminals, using illustrative vehicle parameters."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

GRAVITY = 9.80665


class DriveSample(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    time_s: float = Field(ge=0)
    speed_kmh: float = Field(ge=0)
    grade_pct: float


def demo_route(cruise_seconds: int = 25) -> list[DriveSample]:
    """Three synthetic stop-to-stop legs sampled at 1 Hz."""
    samples = [DriveSample(time_s=0, speed_kmh=0, grade_pct=0)]
    for top_speed, grade in ((36, 0), (43.2, 1.5), (36, -1.5)):
        end = 30 + cruise_seconds
        speeds = [top_speed * min(t / 15, 1, (end - t) / 15) for t in range(1, end + 1)]
        samples[-1].grade_pct = grade
        for speed in speeds + [0] * 10:
            samples.append(DriveSample(time_s=len(samples), speed_kmh=speed, grade_pct=grade))
    return samples


class Vehicle(BaseModel):
    """Illustrative 12 m bus. Supply measured parameters when available."""

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    curb_mass_kg: float = Field(default=12_000, gt=0)
    passenger_mass_kg: float = Field(default=2_000, ge=0)
    drag_area_m2: float = Field(default=5.5, ge=0)
    rolling_coefficient: float = Field(default=0.008, ge=0)
    air_density_kg_m3: float = Field(default=1.2, gt=0)
    drive_efficiency: float = Field(default=0.9, gt=0, le=1)
    drive_loss_at_100_kw: float = Field(default=0, ge=0)
    regen_efficiency: float = Field(default=0.7, gt=0, le=1)
    regen_limit_kw: float = Field(default=100, ge=0, description="Battery-side regeneration limit")
    auxiliary_kw: float = Field(default=4, ge=0)
    heating_setpoint_c: float = 18
    heating_kw_per_c: float = Field(default=0, ge=0)
    cooling_setpoint_c: float = 24
    cooling_kw_per_c: float = Field(default=0.5, ge=0)


@dataclass(frozen=True)
class EnergyBreakdown:
    duration_s: float
    distance_km: float
    wheel_traction_kwh: float
    wheel_braking_kwh: float
    drive_loss_kwh: float
    regen_loss_kwh: float
    friction_braking_kwh: float
    recovered_kwh: float
    auxiliary_kwh: float
    heating_kwh: float
    cooling_kwh: float

    @property
    def battery_kwh(self) -> float:
        return (self.wheel_traction_kwh + self.drive_loss_kwh + self.auxiliary_kwh
                + self.heating_kwh + self.cooling_kwh - self.recovered_kwh)


def wheel_demand(time_s, speed_kmh, grade_pct, vehicle: Vehicle):
    """Interval duration (s), distance (m), and signed wheel power (kW)."""
    dt = np.diff(time_s)
    invalid = np.flatnonzero((dt <= 0) | (dt > 5))
    if len(invalid):
        i = int(invalid[0]) + 1
        raise ValueError(f"Sample {i + 1} must follow sample {i} by more than 0 and at most 5 seconds.")
    speed = np.asarray(speed_kmh) / 3.6
    v0, v1 = speed[:-1], speed[1:]
    distance = (v0 + v1) * dt / 2
    angle = np.arctan(np.asarray(grade_pct)[:-1] / 100)
    mass = vehicle.curb_mass_kg + vehicle.passenger_mass_kg
    drag = 0.5 * vehicle.air_density_kg_m3 * vehicle.drag_area_m2
    road_force = mass * GRAVITY * (np.sin(angle) + vehicle.rolling_coefficient * np.cos(angle))
    kinetic_j = 0.5 * mass * (v1**2 - v0**2)
    # Integrate drag power over a linear speed ramp.
    drag_j = drag * dt * (v0**3 + v0**2 * v1 + v0 * v1**2 + v1**3) / 4
    return dt, distance, (kinetic_j + road_force * distance + drag_j) / (1000 * dt)


def power_flows(wheel_kw, ambient_c, vehicle: Vehicle):
    """Traction, braking, drive loss, recovered, regen loss, heating and cooling power in kW."""
    traction = np.maximum(wheel_kw, 0)
    braking = np.maximum(-wheel_kw, 0)
    drive_loss = traction * (1 / vehicle.drive_efficiency - 1) + vehicle.drive_loss_at_100_kw * (traction / 100)**2
    # shortcut: interval-average braking power. Use finer sampling for short power peaks.
    regen_input = np.minimum(braking, vehicle.regen_limit_kw / vehicle.regen_efficiency)
    recovered = regen_input * vehicle.regen_efficiency
    heating = np.maximum(vehicle.heating_setpoint_c - ambient_c, 0) * vehicle.heating_kw_per_c
    cooling = np.maximum(ambient_c - vehicle.cooling_setpoint_c, 0) * vehicle.cooling_kw_per_c
    return traction, braking, drive_loss, recovered, regen_input - recovered, heating, cooling


def replay(samples: list[DriveSample], vehicle: Vehicle, ambient_c: float) -> EnergyBreakdown:
    """Replay a time-ordered trace. Each grade applies until the next sample."""
    if len(samples) < 2:
        raise ValueError("Supply at least two drive samples.")
    if not math.isfinite(ambient_c):
        raise ValueError("Ambient temperature must be finite.")
    dt, distance, wheel = wheel_demand(
        [s.time_s for s in samples], [s.speed_kmh for s in samples], [s.grade_pct for s in samples], vehicle,
    )
    traction, braking, drive_loss, recovered, regen_loss, heating, cooling = power_flows(wheel, ambient_c, vehicle)
    hours = dt / 3600
    return EnergyBreakdown(
        duration_s=float(dt.sum()),
        distance_km=float(distance.sum() / 1000),
        wheel_traction_kwh=float(traction @ hours),
        wheel_braking_kwh=float(braking @ hours),
        drive_loss_kwh=float(drive_loss @ hours),
        regen_loss_kwh=float(regen_loss @ hours),
        friction_braking_kwh=float(np.maximum(braking - recovered - regen_loss, 0) @ hours),
        recovered_kwh=float(recovered @ hours),
        auxiliary_kwh=float(vehicle.auxiliary_kw * hours.sum()),
        heating_kwh=float(heating * hours.sum()),
        cooling_kwh=float(cooling * hours.sum()),
    )

"""One-RC LFP equivalent circuit. Positive current and terminal power discharge the cell."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CellFit(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, frozen=True)

    temperature_c: float
    capacity_ah: float = Field(gt=0)
    ocv_discharge_v: tuple[float, ...]
    ocv_charge_v: tuple[float, ...]
    r0_ohm: float = Field(gt=0)
    r0_low_soc_ohm: float = Field(ge=0)
    rp_ohm: float = Field(gt=0)
    tau_s: float = Field(gt=0)
    hysteresis_per_soc: float = Field(ge=0)

    @model_validator(mode="after")
    def check_curves(self):
        if len(self.ocv_charge_v) != len(self.ocv_discharge_v) or len(self.ocv_charge_v) < 2:
            raise ValueError("OCV branches need equal-length grids of at least two points.")
        if min(*self.ocv_discharge_v, *self.ocv_charge_v) <= 0:
            raise ValueError("Cell OCV must be positive.")
        return self

    def voltage_and_resistance(self, soc, hysteresis):
        grid = np.linspace(0, 1, len(self.ocv_charge_v))
        low = np.interp(soc, grid, self.ocv_discharge_v)
        high = np.interp(soc, grid, self.ocv_charge_v)
        return low + (1 + hysteresis) * (high - low) / 2, self.r0_ohm + self.r0_low_soc_ohm * (1 - soc)**2


def approach(initial, target, exposure):
    """Exact first-order update under constant input."""
    return target + (initial - target) * math.exp(-exposure)


def first_order_trace(target, exposure, initial):
    """States at interval boundaries for targets held piecewise constant."""
    states = np.empty(len(exposure) + 1)
    states[0] = initial
    gain = -np.expm1(-np.asarray(exposure))
    value = initial
    for i, (drive, weight) in enumerate(zip(np.broadcast_to(target, gain.shape), gain, strict=True), start=1):
        value += weight * (drive - value)
        states[i] = value
    return states


def current_response(fit: CellFit, time_s, current_a, soc):
    """Replay a fully charged test cycle from rest, using its coulomb-counted SOC."""
    dt = np.diff(time_s)
    pol = first_order_trace(fit.rp_ohm * current_a[:-1], dt / fit.tau_s, 0)
    hyst = first_order_trace(-np.sign(current_a[:-1]), fit.hysteresis_per_soc * np.abs(np.diff(soc)), 1)
    ocv, resistance = fit.voltage_and_resistance(soc, hyst)
    voltage = ocv - current_a * resistance - pol
    heat = current_a[:-1]**2 * resistance[:-1] + ((pol[:-1] + pol[1:]) / 2)**2 / fit.rp_ohm
    return voltage, heat


def thermal_response(time_s, heat_w, initial_c, ambient_c, heat_capacity_j_per_k, conductance_w_per_k):
    """Lumped temperature driven by irreversible dissipation and ambient cooling."""
    target = ambient_c + heat_w / conductance_w_per_k
    return first_order_trace(target, np.diff(time_s) * conductance_w_per_k / heat_capacity_j_per_k, initial_c)


@dataclass(frozen=True)
class CellState:
    soc: float
    temperature_c: float
    polarization_v: float = 0
    hysteresis: float = 0


@dataclass(frozen=True)
class CellStep:
    state: CellState
    current_a: float
    terminal_v: float
    heat_w: float


class CellModel:
    def __init__(self, fits: list[CellFit], heat_capacity_j_per_k: float = 75, conductance_w_per_k: float = 0.35):
        if not fits or len({fit.temperature_c for fit in fits}) != len(fits):
            raise ValueError("Cell fits must have distinct temperatures.")
        if not all(math.isfinite(x) and x > 0 for x in (heat_capacity_j_per_k, conductance_w_per_k)):
            raise ValueError("Thermal coefficients must be finite and positive.")
        self.fits = tuple(sorted(fits, key=lambda fit: fit.temperature_c))
        self.heat_capacity = heat_capacity_j_per_k
        self.conductance = conductance_w_per_k
        self.temperatures = np.array([fit.temperature_c for fit in self.fits])
        self.capacity_reference_ah = float(np.interp(25, self.temperatures, [fit.capacity_ah for fit in self.fits]))

    def step_power(self, state: CellState, power_w: float, dt_s: float, ambient_c: float,
                   soc_min: float = 0, soc_max: float = 1) -> CellStep:
        """Solve the circuit's low-current power branch, with charging curtailed at the SOC cap."""
        values = (state.soc, state.temperature_c, state.polarization_v, state.hysteresis, power_w, dt_s, ambient_c)
        if (not all(map(math.isfinite, values)) or dt_s <= 0 or not -1 <= state.hysteresis <= 1
                or not 0 <= soc_min <= state.soc <= soc_max <= 1):
            raise ValueError("Invalid battery state, power, duration or SOC limits.")
        idx = int(np.searchsorted(self.temperatures, state.temperature_c))
        left, right = self.fits[max(idx - 1, 0)], self.fits[min(idx, len(self.fits) - 1)]
        w = 0 if left is right else (state.temperature_c - left.temperature_c) / (right.temperature_c - left.temperature_c)
        ocv0, r0 = left.voltage_and_resistance(state.soc, state.hysteresis)
        ocv1, r1 = right.voltage_and_resistance(state.soc, state.hysteresis)
        emf = float(ocv0 + w * (ocv1 - ocv0)) - state.polarization_v
        resistance = float(r0 + w * (r1 - r0))
        rp = left.rp_ohm + w * (right.rp_ohm - left.rp_ohm)
        tau = left.tau_s + w * (right.tau_s - left.tau_s)
        rate = left.hysteresis_per_soc + w * (right.hysteresis_per_soc - left.hysteresis_per_soc)
        # A fixed charge inventory prevents SOC from jumping when the cell warms up.
        inventory = self.capacity_reference_ah * 3600
        disc = emf**2 - 4 * resistance * power_w
        if emf <= 0 or disc < 0:
            raise ValueError("Requested discharge power exceeds the circuit's feasible power.")
        current = 2 * power_w / (emf + math.sqrt(disc))
        # Match the CALCE test's terminal window. Only charge may be curtailed.
        current = max(current, -(soc_max - state.soc) * inventory / dt_s, min(0, (emf - 3.6) / resistance))
        terminal = emf - resistance * current
        if power_w > 0 and terminal < 2.0:
            raise ValueError("Requested discharge would cross the cell's 2.0 V limit.")
        soc = state.soc - current * dt_s / inventory
        if soc < soc_min - 1e-10:
            raise ValueError("The drive would cross the minimum SOC.")
        pol = approach(state.polarization_v, rp * current, dt_s / tau)
        hyst = approach(state.hysteresis, -math.copysign(1, current), rate * abs(soc - state.soc))
        # shortcut: lumped irreversible heat only. Obtain cell/pack thermal data before using temperature as a control limit.
        heat = current**2 * resistance + ((state.polarization_v + pol) / 2)**2 / rp
        temp = approach(state.temperature_c, ambient_c + heat / self.conductance,
                        dt_s * self.conductance / self.heat_capacity)
        return CellStep(CellState(min(soc_max, max(soc, soc_min)), temp, pol, hyst),
                        current, terminal, heat)


def load_cell_model(path: Path) -> CellModel:
    calibration = json.loads(path.read_text(encoding="utf-8"))
    thermal = calibration["thermal"]
    return CellModel([CellFit.model_validate(fit) for fit in calibration["fits"]],
                     thermal["heat_capacity_j_per_k"], thermal["conductance_w_per_k"])

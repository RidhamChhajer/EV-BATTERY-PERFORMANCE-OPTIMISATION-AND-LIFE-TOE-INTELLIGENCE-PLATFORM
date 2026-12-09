"""Translate a battery-terminal drive trace and depot schedule into a repeating cell day."""
from __future__ import annotations

import csv
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from engine.bus.scenario import Scenario
from engine.cell.circuit import CellModel, CellState
from engine.drive import DriveSample, Vehicle, power_flows, wheel_demand

DAY_S = 24 * 3600


@dataclass(frozen=True)
class TraceDay:
    dt_s: np.ndarray
    soc: np.ndarray                         # state at interval boundaries
    heat_rise_c: np.ndarray                 # cell temperature above the replay ambient, at interval midpoints
    c_rate: np.ndarray                      # signed; positive discharge
    pack_current_a: np.ndarray
    cell_voltage_v: np.ndarray
    drive_pack_kwh: float
    depot_pack_kwh: float
    regen_curtailed_kwh: float
    depot_charge_s: np.ndarray              # starts, seconds after departure
    depot_charge_dt_s: np.ndarray
    depot_charge_kwh: np.ndarray            # delivered battery-terminal energy per interval

    @property
    def equivalent_full_cycles(self) -> float:
        return float(np.abs(np.diff(self.soc)).sum() / 2)


def write_trace_csv(stream, day: TraceDay) -> None:
    end = np.cumsum(day.dt_s)
    writer = csv.writer(stream)
    writer.writerow(("elapsed_s", "duration_s", "soc_start_pct", "soc_end_pct", "current_a",
                     "cell_terminal_v", "c_rate", "cell_rise_c"))
    writer.writerows(zip(end - day.dt_s, day.dt_s, day.soc[:-1] * 100, day.soc[1:] * 100,
                         day.pack_current_a, day.cell_voltage_v, day.c_rate, day.heat_rise_c, strict=True))


def drive_power(samples: list[DriveSample], vehicle: Vehicle, ambient_c: float) -> tuple[np.ndarray, np.ndarray]:
    if len(samples) < 2:
        raise ValueError("A drive trace requires at least two samples.")
    dt, _, wheel = wheel_demand(
        [s.time_s for s in samples], [s.speed_kmh for s in samples], [s.grade_pct for s in samples], vehicle,
    )
    traction, _, loss, recovered, _, heating, cooling = power_flows(wheel, ambient_c, vehicle)
    return dt, traction + loss - recovered + vehicle.auxiliary_kw + heating + cooling


def prepare_trace_day(scenario: Scenario, model: CellModel, drive_dt_s, drive_kw, ambient_c: float,
                      series_cells: int = 200) -> Callable[[float], TraceDay]:
    """Replay the drive once and return a function that completes the day at a chosen charge start."""
    dt, demand = np.asarray(drive_dt_s, dtype=float), np.asarray(drive_kw, dtype=float)
    if (dt.ndim != 1 or len(dt) == 0 or dt.shape != demand.shape or not np.isfinite(dt).all()
            or not np.isfinite(demand).all() or np.any(dt <= 0) or np.any(dt > 5)
            or not np.isfinite(ambient_c) or not isinstance(series_cells, int) or series_cells <= 0):
        raise ValueError("Supply finite drive power, intervals of up to five seconds and a positive series count.")
    drive_end = float(dt.sum())
    top, reserve = scenario.soc_max_pct / 100, scenario.soc_min_pct / 100
    # Equivalent parallel count from assumed nominal energy; actual series/parallel topology is not known.
    cell_count = scenario.pack_kwh * 1000 / (3.2 * model.capacity_reference_ah)
    parallel = cell_count / series_cells
    initial = CellState(top, ambient_c, hysteresis=1)

    def advance(state, seconds, pack_kw, records):
        step = model.step_power(state, pack_kw * 1000 / cell_count, seconds, ambient_c, reserve, top)
        records.append((seconds, step.state.soc, (state.temperature_c + step.state.temperature_c) / 2 - ambient_c,
                        step.current_a / model.capacity_reference_ah, step.current_a * parallel, step.terminal_v))
        return step.state, seconds / 3600 * step.current_a * step.terminal_v * cell_count / 1000

    drive_records = []
    arrival, drive_energy, curtailment = initial, 0.0, 0.0
    for seconds, power in zip(dt, demand, strict=True):
        arrival, actual = advance(arrival, float(seconds), float(power), drive_records)
        drive_energy += actual
        if power < 0:
            curtailment += max(actual - power * seconds / 3600, 0)

    def schedule(start_hour: float) -> TraceDay:
        if not np.isfinite(start_hour) or not 0 <= start_hour < 24:
            raise ValueError("Depot charge start must be a finite local hour in [0, 24).")
        charge_at = (start_hour - scenario.departure_hour) % 24 * 3600
        if charge_at < drive_end - 1e-7:
            raise ValueError("Drive trace must finish before the depot charge slot.")
        clock, state = drive_end, arrival
        records, charge = drive_records.copy(), []
        while clock < charge_at:
            seconds = min(60, charge_at - clock)
            state, _ = advance(state, seconds, 0, records)
            clock += seconds
        while state.soc < top - 1e-10 and clock < DAY_S:
            seconds = min(15, DAY_S - clock)
            state, actual = advance(state, seconds, -scenario.charge_power_kw, records)
            charge.append((clock, seconds, -actual))
            clock += seconds
        if state.soc < top - 1e-8:
            raise ValueError("Depot charging does not restore the departure SOC by the next departure.")
        while clock < DAY_S:
            seconds = min(60, DAY_S - clock)
            state, _ = advance(state, seconds, 0, records)
            clock += seconds
        duration, soc, rise, rates, currents, volts = np.asarray(records).T
        charge_s, charge_dt, charge_kwh = np.asarray(charge).reshape(-1, 3).T
        return TraceDay(duration, np.r_[top, soc], rise, rates, currents, volts, drive_energy,
                        float(charge_kwh.sum()), curtailment, charge_s, charge_dt, charge_kwh)

    return schedule


def build_trace_day(scenario: Scenario, model: CellModel, drive_dt_s, drive_kw, ambient_c: float,
                    series_cells: int = 200) -> TraceDay:
    """Drive from departure, wait for the depot slot, recharge, then rest until the next departure."""
    return prepare_trace_day(scenario, model, drive_dt_s, drive_kw, ambient_c, series_cells)(scenario.charge_start_hour)

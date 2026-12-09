"""Optimise a single bus's depot charging while preserving the recorded duty cycle."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from engine.bus.scenario import Scenario
from engine.cell.circuit import CellModel
from engine.cell.drive_cycle import TraceDay, prepare_trace_day
from engine.decide.electricity import charging_schedule_cost, grid_schedule_cost
from engine.decide.replacement import first_crossing
from engine.reference.simulate import RefCurves, trace_reference_curves


@dataclass(frozen=True)
class ModelOutcome:
    p10_years: float | None
    p50_years: float | None
    p90_years: float | None
    p10_retention_at_horizon: float
    p50_retention_at_horizon: float
    annual_pack_cost_upper_inr: float


@dataclass(frozen=True)
class DepotOption:
    charge_start_hour: float
    charge_finish_hour: float
    charge_cap_pct: float
    minutes_to_departure: float
    minimum_soc_pct: float
    equivalent_route_reserve_at_replacement_pct: float
    grid_kwh_per_day: float
    annual_electricity_inr: float
    worst_model_annual_cost_upper_inr: float
    ageing: dict[str, ModelOutcome]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class DepotResult:
    baseline: DepotOption
    selected: DepotOption
    candidate_count: int
    rejected_feasibility: int
    rejected_ageing: int
    reserve_fraction: float


def reserve_at_replacement(s: Scenario, day: TraceDay) -> float:
    """Extra equivalent route capacity as a fraction of this duty at the replacement threshold."""
    swing = day.soc[0] - day.soc.min()
    if swing <= 0:
        raise ValueError("Depot optimisation requires a route with a positive SOC swing.")
    return float(s.threshold * (s.soc_max_pct - s.soc_min_pct) / 100 / swing - 1)


def assess(s: Scenario, day: TraceDay, reserve: float, pack_price: float,
           grid_intervals: tuple[tuple[float, float, float], ...] = (), curves: RefCurves | None = None) -> DepotOption:
    starts = s.departure_hour + day.depot_charge_s / 3600
    hours = day.depot_charge_dt_s / 3600
    energy = day.depot_charge_kwh
    finish = float(starts[-1] + hours[-1])
    daily_bill = charging_schedule_cost(s, zip(starts, hours, energy, strict=True)) + grid_schedule_cost(s, grid_intervals)
    annual_bill = daily_bill * s.operating_days_per_year
    if curves is None:
        curves = trace_reference_curves(s, day)
    retention = 1 - np.clip(curves.cal_loss + curves.cyc_loss, 0, 1)
    model_rows = np.asarray(curves.model_of_row)
    outcomes = {}
    for name in sorted(set(curves.model_of_row)):
        bands = np.percentile(retention[model_rows == name], (10, 50, 90), axis=0)
        p10, p50, p90 = (float(t) / 12 if np.isfinite(t) else None
                         for t in first_crossing(bands, curves.months, s.threshold))
        upper = pack_price / (s.horizon_years if p50 is None else p50)
        outcomes[name] = ModelOutcome(p10, p50, p90, float(bands[0, -1]), float(bands[1, -1]), upper)
    return DepotOption(
        charge_start_hour=s.charge_start_hour, charge_finish_hour=finish % 24, charge_cap_pct=s.soc_max_pct,
        minutes_to_departure=(s.departure_hour + 24 - finish) * 60, minimum_soc_pct=float(day.soc.min() * 100),
        equivalent_route_reserve_at_replacement_pct=reserve * 100,
        grid_kwh_per_day=day.depot_pack_kwh / s.charger_efficiency + sum(kwh for _, _, kwh in grid_intervals),
        annual_electricity_inr=annual_bill,
        worst_model_annual_cost_upper_inr=annual_bill + max(out.annual_pack_cost_upper_inr for out in outcomes.values()),
        ageing=outcomes, warnings=curves.reasons,
    )


def no_earlier(candidate: ModelOutcome, baseline: ModelOutcome) -> bool:
    for new, old, new_retention, old_retention in (
        (candidate.p10_years, baseline.p10_years, candidate.p10_retention_at_horizon, baseline.p10_retention_at_horizon),
        (candidate.p50_years, baseline.p50_years, candidate.p50_retention_at_horizon, baseline.p50_retention_at_horizon),
    ):
        if old is None:
            if new is not None or new_retention < old_retention - 1e-9:
                return False
        elif new is not None and new < old - 1e-7:
            return False
    return True


def optimise_depot(s: Scenario, circuit: CellModel, dt_s, drive_kw, ambient_c: float,
                   reserve_fraction: float = 0.2) -> DepotResult:
    """Search hourly starts, the first 15-minute slot after arrival, and 5-point lower charge caps."""
    if not math.isfinite(reserve_fraction) or reserve_fraction < 0:
        raise ValueError("The reserve fraction must be finite and non-negative.")
    if s.battery_cost_per_kwh_inr is None:
        raise ValueError("Enter a pack cost per kWh for the annual cost objective.")
    pack_price = s.pack_kwh * s.battery_cost_per_kwh_inr
    charging_schedule_cost(s, ())  # Check that a bill can be computed before replay and ageing.
    try:
        incumbent_schedule = prepare_trace_day(s, circuit, dt_s, drive_kw, ambient_c)
        incumbent = incumbent_schedule(s.charge_start_hour)
    except ValueError as error:
        raise ValueError(f"Baseline depot schedule is infeasible: {error}") from error
    incumbent_reserve = reserve_at_replacement(s, incumbent)
    if not len(incumbent.depot_charge_kwh):
        raise ValueError("The supplied duty cycle has no depot charging demand.")
    if incumbent_reserve + 1e-9 < reserve_fraction:
        raise ValueError("The baseline cannot meet the requested route reserve at replacement.")
    baseline = assess(s, incumbent, incumbent_reserve, pack_price)
    selected = baseline
    caps = {s.soc_max_pct} | {float(cap) for cap in range(40, 101, 5)
                              if s.soc_min_pct + 10 <= cap < s.soc_max_pct}
    drive_hours = float(np.sum(dt_s)) / 3600
    first_slot = (math.ceil((s.departure_hour + drive_hours - 1e-10) * 4) / 4) % 24
    hours = {s.charge_start_hour, first_slot} | {float(hour) for hour in range(24)}
    starts = sorted(hour for hour in hours if (hour - s.departure_hour) % 24 >= drive_hours - 1e-10)
    candidate_count = rejected_feasibility = rejected_ageing = 0
    for cap in sorted(caps, reverse=True):
        candidate = s.model_copy(update={"soc_max_pct": cap})
        try:
            schedule = incumbent_schedule if cap == s.soc_max_pct else prepare_trace_day(candidate, circuit, dt_s, drive_kw, ambient_c)
        except ValueError:
            rejected_feasibility += len(starts)
            candidate_count += len(starts)
            continue
        for hour in starts:
            candidate_count += 1
            if cap == s.soc_max_pct and hour == s.charge_start_hour:
                continue
            try:
                day = schedule(hour)
            except ValueError:
                rejected_feasibility += 1
                continue
            reserve = reserve_at_replacement(candidate, day)
            if reserve + 1e-9 < reserve_fraction or not len(day.depot_charge_kwh):
                rejected_feasibility += 1
                continue
            option = assess(candidate.model_copy(update={"charge_start_hour": hour}), day, reserve, pack_price)
            if not all(no_earlier(option.ageing[name], outcome) for name, outcome in baseline.ageing.items()):
                rejected_ageing += 1
                continue
            if option.worst_model_annual_cost_upper_inr < selected.worst_model_annual_cost_upper_inr - 0.01:
                selected = option
    return DepotResult(baseline, selected, candidate_count, rejected_feasibility, rejected_ageing, reserve_fraction)

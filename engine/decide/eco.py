"""Equal-timetable eco-driving, ageing and rupee optimisation."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import ceil
from typing import Literal

import numpy as np
from pydantic import Field, model_validator

from engine.bus.scenario import Scenario
from engine.cell.circuit import CellModel
from engine.cell.drive_cycle import TraceDay, prepare_trace_day
from engine.decide.depot import DepotOption, assess, no_earlier, reserve_at_replacement
from engine.decide.electricity import charging_schedule_cost, grid_schedule_cost
from engine.eco_drive import Input, Leg, Limits, Route, Segment, add_hvac, cabin, controls, leg_vehicle

EVIDENCE = "Simulation with assumed vehicle and cabin parameters. Route energy and savings need field validation."


class EcoRequest(Input):
    route: Route
    scenario: Scenario
    limits: Limits = Field(default_factory=Limits)
    series_cells: int = Field(default=200, ge=80, le=500)
    baseline_regeneration: float = Field(default=0.7, ge=0, le=1)
    baseline_setpoint_c: float = Field(default=24, ge=18, le=28)
    cabin_limit_c: float = Field(default=34, ge=24, le=45)

    @model_validator(mode="after")
    def check_study(self):
        if self.baseline_setpoint_c >= self.cabin_limit_c:
            raise ValueError("The cooling setpoint must be below the cabin temperature limit.")
        if self.scenario.battery_cost_per_kwh_inr is None:
            raise ValueError("Enter the pack price per kWh for the rupee comparison.")
        charging_schedule_cost(self.scenario, ())
        return self


class Settings(Input):
    mode: Literal["baseline", "recorded", "constant", "optimised"]
    regeneration: float
    setpoint_c: float
    precool_minutes: int = 0


@dataclass(frozen=True)
class RouteSearch:
    profiles_per_leg: list[int]
    tested_transitions: int
    retained_labels: int


@dataclass(frozen=True)
class Duty:
    settings: Settings
    segments: list[Segment]
    power: np.ndarray
    precool_kw: np.ndarray
    max_cabin_c: float
    search: RouteSearch | None

    @property
    def precool_kwh(self) -> float:
        return float(self.precool_kw.sum() / 3600)


@dataclass(frozen=True)
class PlaybackTrace:
    pack_kw: list[float]            # one value for each one-second interval
    soc_pct: list[float]            # one value at each interval boundary, including departure
    energy_kwh: list[float]         # cumulative net battery energy at each interval boundary


@dataclass(frozen=True)
class Strategy:
    settings: Settings
    depot: DepotOption
    route_kwh: float
    requested_route_kwh: float
    grid_precool_kwh: float
    charge_curtailed_kwh: float
    equivalent_full_cycles: float
    peak_c_rate: float
    max_cell_rise_c: float
    max_cabin_c: float
    range_at_replacement_km: float
    segments: list[Segment]
    margins: dict[str, float]
    playback: PlaybackTrace | None = None
    route_search: RouteSearch | None = None


@dataclass(frozen=True)
class Evaluation:
    scenario: Scenario
    day: TraceDay
    grid_precool_kwh: float
    strategy: Strategy


@dataclass(frozen=True)
class Lever:
    stage: str
    route_kwh_saved: float
    annual_electricity_inr_saved: float
    annual_score_inr_saved: float
    candidates: int


@dataclass(frozen=True)
class Trial:
    stage: str
    settings: Settings
    charge_start_hour: float
    charge_cap_pct: float
    route_kwh: float | None = None
    precool_kwh: float | None = None
    annual_electricity_inr: float | None = None
    annual_score_inr: float | None = None
    issue: str | None = None
    route_search: RouteSearch | None = None


@dataclass(frozen=True)
class EcoStudy:
    evidence: str
    baseline: Strategy
    constant_speed: Strategy | None
    selected: Strategy
    distance_km: float
    duration_s: int
    fixed_rate_kwh: float
    fixed_rate_annual_electricity_inr: float | None
    route_savings_pct: float
    grid_savings_pct: float
    annual_electricity_inr_saved: float
    annual_cost_upper_inr_saved: float
    ageing_improved_under_both: bool
    levers: list[Lever]
    trials: list[Trial]
    rejected: list[str]


@dataclass(frozen=True, slots=True)
class Label:
    soc_kwh: float
    score: float
    arc: int
    previous: Label | None


def demo_request() -> EcoRequest:
    return EcoRequest(
        route=Route(legs=[Leg(distance_m=m, drive_s=55, grade_pct=g)
                          for m, g in ((400, 0), (480, 1.5), (400, -1.5))], repetitions=125),
        scenario=Scenario.from_preset("12m", soc_max_pct=95, battery_cost_per_kwh_inr=12000,
                                      electricity_tariff="msedcl_ht_ix"),
    )


def optimise_arcs(route: Route, limits: Limits, s: Scenario, settings: Settings) -> Duty:
    """Distance-ordered DP on stop nodes and 0.5%-pack SOC bins.

    Each arc is a complete speed, braking and coast profile at fixed arrival time.
    Stop speeds are zero; within-leg speed is discretised by the candidate profiles.
    """
    heat, precool, cabin_peak = cabin(route, settings.setpoint_c, settings.precool_minutes)
    arc_sets = [controls(leg, leg_vehicle(route, leg), limits, settings.regeneration, settings.mode)
                for leg in route.legs]
    if any(not arcs for arcs in arc_sets):
        raise ValueError(f"No feasible {settings.mode} speed profile for leg {next(i for i, arcs in enumerate(arc_sets, 1) if not arcs)}.")
    bank = [np.vstack([arc.power for arc in arcs]) for arcs in arc_sets]
    labels = [Label(s.pack_kwh * s.soc_max_pct / 100, 0.0, 0, None)]
    top = labels[0].soc_kwh
    minimum = s.pack_kwh * s.soc_min_pct / 100
    if settings.mode == "optimised":
        minimum = top - s.threshold * (top - minimum) / (1 + limits.replacement_reserve_pct / 100)
    tested = retained = 0
    for index, auxiliary in enumerate(heat):
        powers = bank[index % len(bank)] + auxiliary
        profiles = arc_sets[index % len(bank)]
        previous_profiles = arc_sets[(index - 1) % len(bank)]
        previous_dwell = route.legs[(index - 1) % len(bank)].dwell_s
        energy = powers / 3600
        debt = np.cumsum(energy, axis=1)
        lowest_debt = np.minimum.accumulate(np.minimum(debt, 0), axis=1)
        # A provisional stress penalty on charge throughput and high current.
        wear = (np.abs(energy) * (1 + (powers / s.pack_kwh)**2)).sum(axis=1)
        available = np.flatnonzero(powers.max(axis=1) <= limits.discharge_kw + 1e-7)
        if settings.mode == "recorded":
            available = np.arange(len(profiles))
        tested += len(available) * len(labels)
        following = {}
        for label in labels:
            # Regen above the charge cap is spilled. Check the whole leg against reserve.
            spill = np.maximum(-lowest_debt[available] + label.soc_kwh - top, 0)
            soc = label.soc_kwh - debt[available] - spill
            safe = soc.min(axis=1) >= minimum - 1e-7
            for arc, end, cost in zip(available[safe], soc[safe, -1], wear[available[safe]], strict=True):
                if index and not previous_dwell and settings.mode != "recorded":
                    before = previous_profiles[label.arc].segment.speed_kmh[-2]
                    after = profiles[arc].segment.speed_kmh[1]
                    if (before + after) / 3.6 > limits.jerk_mps3:
                        continue
                score = label.score + label.soc_kwh - end + 0.12 * cost
                bin_key = (int(end / (s.pack_kwh * 0.005)), int(arc) if not route.legs[index % len(bank)].dwell_s else 0)
                prior = following.get(bin_key)
                if prior is None or (score, -end) < (prior.score, -prior.soc_kwh):
                    following[bin_key] = Label(float(end), float(score), int(arc), label)
        if not following:
            raise ValueError(f"Leg {index % len(bank) + 1} in repetition {index // len(bank) + 1} cannot meet power, jerk or SOC constraints.")
        labels = []
        best_score = np.inf
        # Keep the higher-SOC frontier on the route-energy and wear proxy score.
        if route.legs[index % len(bank)].dwell_s:
            for node in sorted(following.values(), key=lambda node: -node.soc_kwh):
                if node.score < best_score:
                    labels.append(node)
                    best_score = node.score
        else:
            labels = list(following.values())
        retained += len(labels)

    node = min(labels, key=lambda label: label.score)
    chosen = []
    while node.previous is not None:
        chosen.append(node.arc)
        node = node.previous
    segments, actual_power = [], []
    elapsed = 0
    for index, arc in enumerate(reversed(chosen)):
        leg_index = index % len(bank)
        profile = add_hvac(arc_sets[leg_index][arc], heat[index])
        elapsed += route.legs[leg_index].drive_s
        segments.append(profile.segment.model_copy(update={"leg": leg_index + 1,
                        "repetition": index // len(bank) + 1, "arrival_s": elapsed}))
        elapsed += route.legs[leg_index].dwell_s
        actual_power.append(profile.power)
    search = RouteSearch([len(arcs) for arcs in arc_sets], tested, retained) if settings.mode == "optimised" else None
    return Duty(settings, segments, np.concatenate(actual_power), precool, cabin_peak, search)


def _grid(s: Scenario, duty: Duty):
    if not duty.settings.precool_minutes:
        return ()
    start = s.departure_hour - duty.settings.precool_minutes / 60
    energy = duty.precool_kw.reshape(-1, 60).sum(axis=1) / 3600
    return tuple((start + minute / 60, 1 / 60, kwh) for minute, kwh in enumerate(energy))


def _check_day(req: EcoRequest, s: Scenario, duty: Duty, day: TraceDay, require_reserve: bool) -> float:
    if not len(day.depot_charge_kwh):
        raise ValueError("The route must have a positive daily depot charging demand.")
    finish_s = day.depot_charge_s[-1] + day.depot_charge_dt_s[-1]
    if finish_s > 86_400 - 60 * duty.settings.precool_minutes + 1e-6:
        raise ValueError("The pack must finish charging before plugged-in pre-cooling.")
    if duty.precool_kw.max(initial=0) > s.charge_power_kw / s.charger_efficiency:
        raise ValueError("The charging bay cannot supply the scheduled energy.")
    reserve = reserve_at_replacement(s, day)
    if require_reserve and reserve * 100 < req.limits.replacement_reserve_pct - 1e-7:
        raise ValueError("The simulated pack falls below the route reserve at replacement.")
    return reserve


def _describe(req: EcoRequest, s: Scenario, duty: Duty, day: TraceDay, reserve: float) -> Evaluation:
    option = assess(s, day, reserve, s.pack_kwh * s.battery_cost_per_kwh_inr, _grid(s, duty))
    legs = req.route.legs
    first_lap = []
    cursor = 0
    for seg in duty.segments:
        end = seg.arrival_s + legs[seg.leg - 1].dwell_s
        # Display the lowest SOC encountered on each leg over the daily repetitions.
        low = float(day.soc[cursor:end + 1].min() * 100)
        if seg.repetition == 1:
            first_lap.append(seg.model_copy(update={"minimum_soc_pct": low}))
        elif low < first_lap[seg.leg - 1].minimum_soc_pct:
            first_lap[seg.leg - 1].minimum_soc_pct = low
        cursor = end
    limit = req.limits
    boundary_jerk = [
        (a.speed_kmh[-2] + b.speed_kmh[1]) / 3.6
        for a, b in zip(duty.segments, duty.segments[1:])
        if not legs[a.leg - 1].dwell_s
    ]
    margins = {
        "Speed (km/h)": min(legs[seg.leg - 1].speed_limit_kmh - seg.peak_kmh for seg in duty.segments),
        "Acceleration (m/s²)": limit.acceleration_mps2 - max(seg.peak_accel_mps2 for seg in duty.segments),
        "Braking (m/s²)": limit.braking_mps2 - max(seg.peak_brake_mps2 for seg in duty.segments),
        "Jerk (m/s³)": limit.jerk_mps3 - max([seg.peak_jerk_mps3 for seg in duty.segments] + boundary_jerk),
        "Motor power (kW)": limit.motor_kw - max(seg.motor_kw for seg in duty.segments),
        "Battery discharge (kW)": limit.discharge_kw - float(duty.power.max()),
        "Battery regen (kW)": limit.regen_kw - max(0, -float(duty.power.min())),
        "Minimum SOC (percentage points)": option.minimum_soc_pct - s.soc_min_pct,
        "Replacement reserve (percentage points)": reserve * 100 - limit.replacement_reserve_pct,
        "Cabin temperature (°C)": req.cabin_limit_c - duty.max_cabin_c,
        "Plug schedule (min)": option.minutes_to_departure - duty.settings.precool_minutes,
    }
    strategy = Strategy(duty.settings, option, day.drive_pack_kwh, float(duty.power.sum() / 3600), duty.precool_kwh,
                        day.regen_curtailed_kwh, day.equivalent_full_cycles, float(np.abs(day.c_rate).max()),
                        float(day.heat_rise_c.max()), duty.max_cabin_c, req.route.km * (1 + reserve), first_lap, margins,
                        route_search=duty.search)
    return Evaluation(s, day, duty.precool_kwh, strategy)


def _with_playback(evaluation: Evaluation, req: EcoRequest) -> Evaluation:
    seconds = sum(leg.drive_s + leg.dwell_s for leg in req.route.legs)
    day = evaluation.day
    kw = day.cell_voltage_v[:seconds] * req.series_cells * day.pack_current_a[:seconds] / 1000
    trace = PlaybackTrace(kw.round(3).tolist(), (day.soc[:seconds + 1] * 100).round(4).tolist(),
                          np.r_[0, np.cumsum(kw / 3600)].round(5).tolist())
    return replace(evaluation, strategy=replace(evaluation.strategy, playback=trace))


def _schedule(req: EcoRequest, circuit: CellModel, s: Scenario, duty: Duty):
    return prepare_trace_day(s, circuit, np.ones(len(duty.power)), duty.power, req.route.ambient_c, req.series_cells)


def run_study(req: EcoRequest, circuit: CellModel) -> tuple[EcoStudy, Evaluation, Evaluation]:
    """Evaluate baselines, then coordinate-search the driving, HVAC and depot levers."""
    s = req.scenario.model_copy(update={"km_per_day": req.route.km})
    baseline_settings = Settings(mode="recorded" if req.route.legs[0].recorded_speed_kmh is not None else "baseline",
                                 regeneration=req.baseline_regeneration, setpoint_c=req.baseline_setpoint_c)
    rejected = []
    trials = []

    def evaluate(settings: Settings, schedule: Scenario, enforce: bool = True) -> Evaluation:
        duty = optimise_arcs(req.route, req.limits, schedule, settings)
        day = _schedule(req, circuit, schedule, duty)(schedule.charge_start_hour)
        reserve = _check_day(req, schedule, duty, day, enforce)
        if enforce and duty.max_cabin_c > req.cabin_limit_c:
            raise ValueError("Peak cabin temperature exceeds the specified limit.")
        return _describe(req, schedule, duty, day, reserve)

    baseline = evaluate(baseline_settings, s, False)
    if baseline.strategy.route_kwh <= 0:
        raise ValueError("The baseline route must consume positive battery energy.")
    constant = None
    try:
        constant = evaluate(baseline_settings.model_copy(update={"mode": "constant"}), s, False).strategy
    except ValueError as error:
        rejected.append(f"Constant-speed comparator: {error}")
    steps = []
    incumbent = baseline
    feasible = min(baseline.strategy.margins.values()) >= -1e-6

    def score(evaluation: Evaluation) -> float:
        return evaluation.strategy.depot.worst_model_annual_cost_upper_inr

    def log(stage, settings, schedule, option=None, issue=None):
        trials.append(Trial(stage, settings, schedule.charge_start_hour, schedule.soc_max_pct,
                            option.strategy.route_kwh if option else None, option.grid_precool_kwh if option else None,
                            option.strategy.depot.annual_electricity_inr if option else None,
                            score(option) if option else None, issue, option.strategy.route_search if option else None))

    def record(stage, variants):
        nonlocal incumbent, feasible
        before = incumbent.strategy
        tested = 0
        for settings in variants:
            tested += 1
            try:
                option = evaluate(settings, s)
            except ValueError as error:
                rejected.append(f"{stage}: {error}")
                log(stage, settings, s, issue=str(error))
                continue
            log(stage, settings, s, option)
            if not feasible or score(option) < score(incumbent) - 0.01:
                incumbent, feasible = option, True
        now = incumbent.strategy
        steps.append(Lever(stage, before.route_kwh - now.route_kwh,
                           before.depot.annual_electricity_inr - now.depot.annual_electricity_inr,
                           before.depot.worst_model_annual_cost_upper_inr - now.depot.worst_model_annual_cost_upper_inr, tested))

    eco = baseline_settings.model_copy(update={"mode": "optimised"})
    record("Speed, acceleration, coasting and braking", [eco])
    active = incumbent.strategy.settings.model_copy(update={"mode": "optimised"})
    record("Regeneration strength", [active.model_copy(update={"regeneration": r})
                                    for r in (0.45, 1.0) if r != active.regeneration])
    active = incumbent.strategy.settings.model_copy(update={"mode": "optimised"})
    warm = min(28, req.baseline_setpoint_c + 2, req.cabin_limit_c - 0.5)
    climate_trials = sorted({(warm, 0), (warm, 30), (warm, 60), (active.setpoint_c, 30), (warm, 90)})
    strengths = (active.regeneration,) if feasible else sorted({active.regeneration, 1.0})
    record("Cabin cooling and plugged-in pre-cooling", [
        active.model_copy(update={"setpoint_c": t, "precool_minutes": p, "regeneration": r})
        for r in strengths for t, p in climate_trials
    ])
    before = incumbent.strategy
    active = incumbent.strategy.settings.model_copy(update={"mode": "optimised"})
    arrivals = (s.departure_hour + req.route.seconds / 3600)
    first_slot = ceil(arrivals * 4 - 1e-8) / 4
    starts = sorted({s.charge_start_hour, first_slot % 24, 12.0, 13.0, 14.0, 22.0, 0.0, 3.0})
    caps = sorted({s.soc_max_pct, *(c for c in (65, 75, 85) if s.soc_min_pct + 10 <= c <= s.soc_max_pct)})
    depot_trials = 0
    for cap in caps:
        base = s.model_copy(update={"soc_max_pct": cap})
        try:
            duty = optimise_arcs(req.route, req.limits, base, active)
            if duty.max_cabin_c > req.cabin_limit_c:
                continue
            replay = _schedule(req, circuit, base, duty)
        except ValueError as error:
            rejected.append(f"Charge cap {cap:g}%: {error}")
            log("Charge start and cap", active, base, issue=str(error))
            continue
        finalist = None
        # For a fixed cap, screen feasible starts by metered energy charge.
        for start in starts:
            depot_trials += 1
            trial = base.model_copy(update={"charge_start_hour": start})
            try:
                day = replay(start)
                reserve = _check_day(req, trial, duty, day, True)
            except ValueError:
                continue
            hours = day.depot_charge_dt_s / 3600
            energy = day.depot_charge_kwh
            bill = charging_schedule_cost(trial, zip(trial.departure_hour + day.depot_charge_s / 3600, hours, energy, strict=True))
            bill += grid_schedule_cost(trial, _grid(trial, duty))
            if finalist is None or bill < finalist[0] - 1e-8:
                finalist = bill, trial, day, reserve
        if finalist:
            _, trial, day, reserve = finalist
            option = _describe(req, trial, duty, day, reserve)
            log("Charge start and cap", active, trial, option)
            if not feasible or score(option) < score(incumbent) - 0.01:
                incumbent, feasible = option, True
    if not feasible:
        raise ValueError("No strategy meets all constraints, including cabin comfort and replacement reserve.")
    selected = incumbent.strategy
    steps.append(Lever("Charge start and cap", before.route_kwh - selected.route_kwh,
                       before.depot.annual_electricity_inr - selected.depot.annual_electricity_inr,
                       before.depot.worst_model_annual_cost_upper_inr - selected.depot.worst_model_annual_cost_upper_inr,
                       depot_trials))
    base = baseline.strategy
    improve = all(no_earlier(selected.depot.ageing[name], life) and life.p50_years is not None
                  and (selected.depot.ageing[name].p50_years is None
                       or selected.depot.ageing[name].p50_years > life.p50_years + 1e-7)
                  for name, life in base.depot.ageing.items())
    fixed = s.kwh_per_km * req.route.km
    fixed_hours = fixed / s.charge_power_kw
    fixed_start = (s.charge_start_hour - s.departure_hour) % 24
    fixed_bill = None
    if fixed_start >= req.route.seconds / 3600 and fixed_start + fixed_hours <= 24:
        fixed_bill = charging_schedule_cost(s, [(s.charge_start_hour, fixed_hours, fixed)]) * s.operating_days_per_year
    baseline = _with_playback(baseline, req)
    incumbent = _with_playback(incumbent, req)
    study = EcoStudy(EVIDENCE, baseline.strategy, constant, incumbent.strategy, req.route.km, req.route.seconds, fixed, fixed_bill,
                     100 * (1 - selected.route_kwh / base.route_kwh),
                     100 * (1 - selected.depot.grid_kwh_per_day / base.depot.grid_kwh_per_day),
                     base.depot.annual_electricity_inr - selected.depot.annual_electricity_inr,
                     score(baseline) - score(incumbent), improve, steps, trials, list(dict.fromkeys(rejected)))
    return study, baseline, incumbent

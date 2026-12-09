"""Run the Phase 3 single-bus depot optimisation on the built-in route or a Phase 1 CSV."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import numpy as np

from engine.bus.scenario import Scenario
from engine.cell.circuit import load_cell_model
from engine.cell.drive_cycle import drive_power
from engine.decide.depot import optimise_depot
from engine.decide.electricity import hhmm
from engine.drive import Vehicle, replay
from scripts.replay_drive import demo_route, load_trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, help="Phase 1 time_s,speed_kmh,grade_pct CSV.")
    parser.add_argument("--ambient-c", type=float, help="Required with --trace. Demo default: 25 C.")
    parser.add_argument("--repeats", type=int, help="Route repetitions per day. Demo default: 125.")
    parser.add_argument("--scenario", type=Path, help="Scenario JSON for baseline charging, pack price and tariff.")
    parser.add_argument("--reserve", type=float, default=0.2, help="Extra fraction of route capacity at replacement.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.trace and args.ambient_c is None:
        parser.error("--ambient-c is required for a CSV trace")
    ambient = 25 if args.ambient_c is None else args.ambient_c
    repeats = (1 if args.trace else 125) if args.repeats is None else args.repeats
    if repeats <= 0:
        parser.error("--repeats must be positive")
    try:
        samples, vehicle = (load_trace(args.trace) if args.trace else demo_route()), Vehicle()
        dt, power = drive_power(samples, vehicle, ambient)
        route = replay(samples, vehicle, ambient)
        if route.distance_km <= 0 or route.battery_kwh <= 0:
            raise ValueError("The route must travel a positive distance and consume net battery energy.")
        defaults = Scenario.from_preset(soc_max_pct=95, battery_cost_per_kwh_inr=12000,
                                        electricity_tariff="msedcl_ht_ix")
        inputs = defaults if args.scenario is None else Scenario.model_validate_json(args.scenario.read_text(encoding="utf-8"))
        s = Scenario.model_validate({**inputs.model_dump(), "km_per_day": route.distance_km * repeats,
                                     "kwh_per_km": route.battery_kwh / route.distance_km})
        circuit = load_cell_model(Path("engine/artifacts/drive_phase2_calce.json"))
        result = optimise_depot(s, circuit, np.tile(dt, repeats), np.tile(power, repeats), ambient, args.reserve)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    baseline, selected = result.baseline, result.selected
    reduction = baseline.annual_electricity_inr - selected.annual_electricity_inr
    record = {
        "evidence": ("User-supplied route" if args.trace else "Synthetic route") + " with an illustrative pack and vehicle.",
        "scenario": s.model_dump(),
        "score": "Electricity plus the larger of the two annual pack cost upper bounds; censored life uses horizon for the bound.",
        "annual_electricity_savings_inr": reduction,
        **asdict(result),
    }
    if args.output:
        args.output.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(record["evidence"])
    print(f"Fixed route: {s.km_per_day:g} km in {(dt.sum() * repeats / 3600):.2f} h | tariff: {s.electricity_tariff}")
    print(f"Grid: {result.candidate_count} candidates, {result.rejected_feasibility} infeasible, "
          f"{result.rejected_ageing} rejected by the ageing guard")
    for label, option in (("Baseline", baseline), ("Selected", selected)):
        print(f"{label}: {option.charge_cap_pct:g}% SOC cap, "
              f"{hhmm(option.charge_start_hour)} to {hhmm(option.charge_finish_hour)}, "
              f"{option.equivalent_route_reserve_at_replacement_pct:.1f}% estimated reserve at replacement, "
              f"INR {option.annual_electricity_inr:,.0f}/year electricity, "
              f"INR {option.worst_model_annual_cost_upper_inr:,.0f}/year conservative cost score")
        for model, life in option.ageing.items():
            p10 = f"{life.p10_years:.2f} years" if life.p10_years is not None else f">{s.horizon_years} years"
            p50 = f"{life.p50_years:.2f} years" if life.p50_years is not None else f">{s.horizon_years} years"
            print(f"  {model}: replacement p10 {p10}, p50 {p50}")
    print(f"Modelled annual electricity saving: INR {reduction:,.0f}")


if __name__ == "__main__":
    main()

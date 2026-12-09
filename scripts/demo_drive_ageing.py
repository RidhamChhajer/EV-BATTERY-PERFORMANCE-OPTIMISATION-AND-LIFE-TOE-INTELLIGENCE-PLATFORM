"""Demonstrate Phase 2 on an illustrative drive day and a lower depot charge cap."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from engine.bus.scenario import Scenario
from engine.cell.circuit import load_cell_model
from engine.cell.drive_cycle import build_trace_day, drive_power
from engine.decide.replacement import first_crossing
from engine.drive import Vehicle, replay
from engine.reference.simulate import trace_reference_curves
from scripts.replay_drive import demo_route, load_trace


def summarize(scenario, day):
    curves = trace_reference_curves(scenario, day)
    retention = 1 - np.clip(curves.cal_loss + curves.cyc_loss, 0, 1)
    model_of_row = np.asarray(curves.model_of_row)
    years = {}
    for model in sorted(set(curves.model_of_row)):
        model_bands = np.percentile(retention[model_of_row == model], (10, 50, 90), axis=0)
        crossings = first_crossing(model_bands, curves.months, scenario.threshold)
        years[model] = dict(zip(("p10", "p50", "p90"),
                               [round(float(t) / 12, 3) if np.isfinite(t) else None for t in crossings], strict=True))
    return {
        "drive_pack_kwh": round(day.drive_pack_kwh, 3), "depot_pack_kwh": round(day.depot_pack_kwh, 3),
        "depot_grid_kwh": round(day.depot_pack_kwh / scenario.charger_efficiency, 3),
        "curtailed_regen_kwh": round(day.regen_curtailed_kwh, 3),
        "minimum_soc_percent": round(float(day.soc.min()) * 100, 3),
        "equivalent_full_cycles": round(day.equivalent_full_cycles, 5),
        "peak_discharge_c": round(float(day.c_rate.max()), 3),
        "peak_charge_c": round(float(-day.c_rate.min()), 3),
        "peak_discharge_pack_a": round(float(day.pack_current_a.max()), 3),
        "peak_cell_heat_rise_c": round(float(day.heat_rise_c.max()), 3),
        "cell_terminal_voltage_v_range": [round(float(day.cell_voltage_v.min()), 3), round(float(day.cell_voltage_v.max()), 3)],
        "replacement_years_by_model": years,
        "warnings": list(curves.reasons),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cell-fit", type=Path, default=Path("engine/artifacts/drive_phase2_calce.json"))
    parser.add_argument("--trace", type=Path, help="Phase 1 time_s,speed_kmh,grade_pct CSV.")
    parser.add_argument("--ambient-c", type=float, help="Required with --trace. Demo default: 25 C.")
    parser.add_argument("--repeats", type=int, help="Number of route repetitions in one day. Demo default: 125.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.trace and args.ambient_c is None:
        parser.error("--ambient-c is required for a CSV trace")
    ambient = 25 if args.ambient_c is None else args.ambient_c
    repeats = (1 if args.trace else 125) if args.repeats is None else args.repeats
    if repeats <= 0:
        parser.error("--repeats must be positive")
    cell = load_cell_model(args.cell_fit)
    samples, vehicle = (load_trace(args.trace) if args.trace else demo_route()), Vehicle()
    dt, power = drive_power(samples, vehicle, ambient)
    route = replay(samples, vehicle, ambient)
    if route.distance_km <= 0 or route.battery_kwh <= 0:
        parser.error("The route must travel a positive distance and consume net battery energy.")
    s = Scenario.from_preset("12m", km_per_day=route.distance_km * repeats,
                             kwh_per_km=route.battery_kwh / route.distance_km, soc_max_pct=95)
    variants = {"95_percent_cap": s, "85_percent_cap": s.model_copy(update={"soc_max_pct": 85})}
    days = {key: summarize(candidate, build_trace_day(candidate, cell, np.tile(dt, repeats),
                                                       np.tile(power, repeats), ambient))
            for key, candidate in variants.items()}
    baseline = days["95_percent_cap"]["replacement_years_by_model"]
    lower_cap = days["85_percent_cap"]["replacement_years_by_model"]
    supported = all(
        values["p50"] is not None and lower_cap[model]["p50"] is not None and lower_cap[model]["p50"] > values["p50"]
        for model, values in baseline.items()
    )
    result = {"evidence": ("User-supplied route with assumed vehicle and equivalent pack; no bus validation."
                           if args.trace else "Synthetic route with assumed vehicle and equivalent pack; no bus validation."),
              "distance_km": s.km_per_day, "circuit_replay_ambient_c": ambient, "assumed_series_cells": 200,
              "horizon_years": s.horizon_years, "replacement_threshold": s.threshold,
              "cap_life_gain_estimable_and_positive_in_both_models": supported, "scenarios": days}
    output = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()

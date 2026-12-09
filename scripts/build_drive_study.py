"""Build the depot study's independent lever and operating sensitivity comparisons."""
from __future__ import annotations

import json
import argparse
from dataclasses import asdict
from pathlib import Path

from engine.bus.scenario import Scenario
from engine.cell.circuit import load_cell_model
from engine.decide.depot_study import compare_options, scheduled_option, study_route
from engine.drive import Vehicle, demo_route

ARTIFACTS = Path("engine/artifacts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, help="Also write the selected-schedule PDF.")
    args = parser.parse_args()
    saved = json.loads((ARTIFACTS / "drive_phase3_depot.json").read_text(encoding="utf-8"))
    circuit = load_cell_model(ARTIFACTS / "drive_phase2_calce.json")
    base = Scenario.model_validate(saved["scenario"])
    reserve = saved["reserve_fraction"]
    chosen = {k: saved["selected"][k] for k in ("charge_start_hour", "charge_cap_pct")}
    chosen_update = {"charge_start_hour": chosen["charge_start_hour"], "soc_max_pct": chosen["charge_cap_pct"]}
    vehicle, ambient = Vehicle(), 25
    duty, dt, power = study_route(base, demo_route(), vehicle, ambient, 125)
    baseline = scheduled_option(duty, circuit, dt, power, ambient)
    selected = scheduled_option(duty.model_copy(update=chosen_update), circuit, dt, power, ambient)
    for name, current in (("baseline", baseline), ("selected", selected)):
        if json.loads(json.dumps(asdict(current))) != saved[name]:
            raise ValueError(f"Phase 3 {name} differs from the replay. Regenerate the Phase 3 result first.")

    levers = []
    for label, update in (
        ("Change charge start only", {"charge_start_hour": chosen["charge_start_hour"]}),
        ("Lower SOC cap only", {"soc_max_pct": chosen["charge_cap_pct"]}),
    ):
        option = scheduled_option(duty.model_copy(update=update), circuit, dt, power, ambient)
        levers.append({"label": label, **asdict(compare_options(baseline, option, reserve))})

    sensitivities = []
    for label, temp, bus, cruise, repeats in (
        ("Hotter ambient (+10 °C)", 35, vehicle, 25, 125),
        ("Heavier passenger load (+30%)", ambient, vehicle.model_copy(update={"passenger_mass_kg": 2600}), 25, 125),
        ("Shorter stop spacing", ambient, vehicle, 10, 200),
    ):
        changed, t, p = study_route(base, demo_route(cruise), bus, temp, repeats)
        example = {"label": label, "distance_km": changed.km_per_day, "duty_hours": float(t.sum()) / 3600,
                   "trial": None, "issue": None}
        try:
            reference = scheduled_option(changed, circuit, t, p, temp)
            plan = scheduled_option(changed.model_copy(update=chosen_update), circuit, t, p, temp)
            example["trial"] = asdict(compare_options(reference, plan, reserve))
        except ValueError as error:
            example["issue"] = str(error)
        sensitivities.append(example)

    report = {**saved, "duty_hours": float(dt.sum()) / 3600, "ambient_c": ambient,
              "levers": levers, "sensitivities": sensitivities}
    out = ARTIFACTS / "drive_phase4_study.json"
    out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Saved the depot study to {out}")
    if args.pdf:
        from backend.app.drive import DriveStudy
        from backend.app.drive_report import build_drive_pdf

        args.pdf.write_bytes(build_drive_pdf(DriveStudy.model_validate(report), compare_options(baseline, selected, reserve)))
        print(f"Saved the depot report to {args.pdf}")


if __name__ == "__main__":
    main()

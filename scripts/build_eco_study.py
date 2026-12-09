"""Rebuild the eco-driving experiment JSON, comparison PDF and cell trace CSVs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.cell.circuit import load_cell_model
from engine.cell.drive_cycle import write_trace_csv
from engine.decide.eco import EcoRequest, demo_request, run_study
from engine.decide.eco_evidence import CellEvidence, DriveEvidence, EcoArtifact, Sensitivity, paired_field_evidence


def drive_evidence(path: Path) -> DriveEvidence:
    raw = json.loads(path.read_text(encoding="utf-8"))
    bouts = raw["holdout_operating_bouts"]
    key = "median_absolute_percentage_error"
    return DriveEvidence(
        study=raw["study"], heldout_bouts=bouts["n"], fitted_linear_mdape_pct=bouts["linear"][key],
        physical_mdape_pct=bouts["physics"][key], boosted_mdape_pct=bouts["boosted"][key],
        boosted_windows_mdape_pct=raw["holdout_5_min_windows"]["boosted"][key],
        boosted_bout_target_passed=raw["accuracy_target_on_available_groups"]["boosted"]["bouts_at_most_half_fitted_linear"],
    )


def cell_evidence(path: Path) -> list[CellEvidence]:
    raw = json.loads(path.read_text(encoding="utf-8"))["holdout"]
    temperatures = sorted({row["temperature_c"] for row in raw})
    evidence = []
    for temperature in temperatures:
        rows = [row for row in raw if row["temperature_c"] == temperature]
        voltage = [row["voltage_mv"]["mae"] for row in rows]
        heat = [row["cell_temperature_c"]["mae"] for row in rows if row.get("cell_temperature_c")]
        evidence.append(CellEvidence(temperature_c=temperature, profiles=len(rows), voltage_mae_mv=(min(voltage), max(voltage)),
                                     temperature_mae_c=(min(heat), max(heat)) if heat else None))
    return evidence


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--artifacts", type=Path, default=Path("engine/artifacts"))
    p.add_argument("--output", type=Path, default=Path("engine/artifacts/eco_study.json"))
    p.add_argument("--request", type=Path, help="Custom EcoRequest JSON. Skip the bundled synthetic sensitivity series.")
    p.add_argument("--field-pairs", type=Path, help="Matched measured mission totals or stop-timed pack telemetry CSV.")
    p.add_argument("--refit", action="store_true", help="Re-fit CARTA from the cached telemetry before rebuilding.")
    p.add_argument("--report-dir", type=Path, help="Optional directory for the PDF and both pack trace CSVs.")
    args = p.parse_args()
    calibration = args.artifacts / "drive_phase2_calce.json"
    circuit = load_cell_model(calibration)
    path = args.artifacts / "eco_drivetrain.json"
    if args.refit:
        from scripts.validate_eco_drivetrain import benchmark
        path.write_text(json.dumps(benchmark(Path("data/drive_phase1")), indent=2) + "\n", encoding="utf-8")
    evidence = drive_evidence(path)
    try:
        paired = paired_field_evidence(args.field_pairs)
    except (ValueError, OSError) as error:
        p.error(str(error))
    req = EcoRequest.model_validate_json(args.request.read_bytes()) if args.request else demo_request()
    study, baseline, selected = run_study(req, circuit)
    print(f"Main route: {study.route_savings_pct:.2f}% battery energy saved", flush=True)
    checks = []
    route = req.route
    if not args.request:
        shorter = [leg.model_copy(update={"distance_m": leg.distance_m * 0.75, "drive_s": round(leg.drive_s * 0.85)})
                   for leg in route.legs]
        cases = [
            ("Hotter ambient (+7 °C)", route.model_copy(update={"ambient_c": route.ambient_c + 7})),
            ("Heavier passenger load (+1,500 kg)", route.model_copy(update={
                "vehicle": route.vehicle.model_copy(update={"passenger_mass_kg": route.vehicle.passenger_mass_kg + 1500}),
            })),
            ("Shorter stop spacing (-25%)", route.model_copy(update={"legs": shorter, "repetitions": 167})),
        ]
        for label, case in cases:
            common = dict(label=label, distance_km=case.km, duty_hours=case.seconds / 3600)
            try:
                result, _, _ = run_study(req.model_copy(update={"route": case}), circuit)
                checks.append(Sensitivity(**common, route_savings_pct=result.route_savings_pct,
                                          grid_savings_pct=result.grid_savings_pct,
                                          annual_electricity_inr_saved=result.annual_electricity_inr_saved,
                                          annual_cost_upper_inr_saved=result.annual_cost_upper_inr_saved))
                print(f"{label}: {result.route_savings_pct:.2f}% battery energy saved", flush=True)
            except ValueError as error:
                checks.append(Sensitivity(**common, issue=str(error)))
                print(f"{label}: {error}", flush=True)
    artifact = EcoArtifact(inputs=req, study=study, sensitivities=checks, drivetrain=evidence, paired=paired,
                           cell_validation=cell_evidence(calibration))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if args.report_dir:
        from backend.app.eco_report import build_eco_pdf
        args.report_dir.mkdir(parents=True, exist_ok=True)
        (args.report_dir / "pack-horizon-eco-drive.pdf").write_bytes(build_eco_pdf(artifact))
        for name, evaluation in (("baseline", baseline), ("selected", selected)):
            with (args.report_dir / f"{name}-cell-trace.csv").open("w", newline="", encoding="utf-8") as stream:
                write_trace_csv(stream, evaluation.day)
    print(args.output, flush=True)


if __name__ == "__main__":
    main()

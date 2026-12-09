"""Run with python -m scripts.replay_drive from the project root."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from engine.bus.scenario import Scenario
from engine.drive import DriveSample, Vehicle, demo_route, replay


def load_trace(path: Path) -> list[DriveSample]:
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        required = {"time_s", "speed_kmh", "grade_pct"}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError("CSV requires time_s, speed_kmh, and grade_pct columns.")
        samples = []
        for row in reader:
            try:
                samples.append(DriveSample.model_validate(row))
            except ValueError as error:
                raise ValueError(f"CSV row {reader.line_num}: {error}") from error
        return samples


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay a bus route and compare its energy with fixed kWh/km.")
    parser.add_argument("trace", nargs="?", type=Path, help="CSV trace. Omit to run the synthetic test route.")
    parser.add_argument("--ambient-c", type=float, help="Ambient temperature in °C. Required for a CSV trace.")
    args = parser.parse_args()
    if args.trace is not None and args.ambient_c is None:
        parser.error("--ambient-c is required for a CSV trace")

    try:
        samples = demo_route() if args.trace is None else load_trace(args.trace)
        ambient_c = 32 if args.ambient_c is None else args.ambient_c
        energy = replay(samples, Vehicle(), ambient_c)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))

    baseline_rate = Scenario.from_preset("12m").kwh_per_km
    print("Phase 1 drive replay | Illustrative vehicle parameters | Not validated on buses")
    print("Trace: synthetic test route" if args.trace is None else f"Trace: {args.trace}")
    print(f"Distance: {energy.distance_km:.3f} km | Time: {energy.duration_s:.1f} s | Ambient: {ambient_c:g} °C")
    for label, value in (
        ("Wheel traction", energy.wheel_traction_kwh),
        ("Wheel braking", energy.wheel_braking_kwh),
        ("Drive losses", energy.drive_loss_kwh),
        ("Regeneration losses", energy.regen_loss_kwh),
        ("Friction braking", energy.friction_braking_kwh),
        ("Recovered to battery", energy.recovered_kwh),
        ("Auxiliary load", energy.auxiliary_kwh),
        ("Cabin heating", energy.heating_kwh),
        ("Cabin cooling", energy.cooling_kwh),
        ("Net battery demand", energy.battery_kwh),
        (f"Fixed baseline at {baseline_rate:g} kWh/km", energy.distance_km * baseline_rate),
    ):
        print(f"{label:<36} {value:8.3f} kWh")
    if energy.distance_km > 0:
        print(f"Replay consumption: {energy.battery_kwh / energy.distance_km:.3f} kWh/km")


if __name__ == "__main__":
    main()

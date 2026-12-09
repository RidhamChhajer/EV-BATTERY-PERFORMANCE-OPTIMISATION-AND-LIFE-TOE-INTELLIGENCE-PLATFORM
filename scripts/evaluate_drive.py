"""Score the Phase 1 energy replay on a manifest of complete held-out trips."""
from __future__ import annotations

import argparse
import csv
import math
from collections.abc import Sequence
from pathlib import Path
from statistics import mean, median

from engine.bus.scenario import Scenario
from engine.drive import Vehicle, replay
from scripts.replay_drive import load_trace


def evaluate(manifest: Path, vehicle: Vehicle) -> list[tuple[str, float, float, float, float]]:
    """Return trace name, distance, observed kWh, replay kWh and baseline kWh."""
    baseline_rate = Scenario.from_preset("12m").kwh_per_km
    results = []
    seen = set()
    with manifest.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        if not {"trace", "ambient_c", "measured_kwh"}.issubset(reader.fieldnames or ()):
            raise ValueError("Manifest requires trace, ambient_c, and measured_kwh columns.")
        for row in reader:
            try:
                name = (row["trace"] or "").strip()
                if not name:
                    raise ValueError("Trace path is required.")
                path = (manifest.parent / name).resolve()
                if path in seen:
                    raise ValueError(f"Duplicate trace: {name}")
                measured = float(row["measured_kwh"] or "")
                if not math.isfinite(measured):
                    raise ValueError("Measured energy must be finite.")
                energy = replay(load_trace(path), vehicle, float(row["ambient_c"] or ""))
                if energy.distance_km <= 0:
                    raise ValueError("An evaluation trip must cover a positive distance.")
            except (OSError, ValueError, csv.Error) as error:
                raise ValueError(f"Manifest row {reader.line_num}: {error}") from error
            seen.add(path)
            results.append((name, energy.distance_km, measured, energy.battery_kwh, energy.distance_km * baseline_rate))
    if not results:
        raise ValueError("Manifest has no evaluation trips.")
    return results


def metrics(observed: Sequence[float], predicted: Sequence[float]) -> tuple[float, float, float | None]:
    errors = [estimate - actual for actual, estimate in zip(observed, predicted, strict=True)]
    relative = [abs(error) / abs(actual) for actual, error in zip(observed, errors, strict=True) if actual != 0]
    return mean(map(abs, errors)), mean(errors), 100 * median(relative) if relative else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="CSV of held-out trips with measured net battery energy.")
    parser.add_argument("--vehicle", type=Path, help="JSON of vehicle parameter overrides.")
    args = parser.parse_args()
    try:
        vehicle = Vehicle() if args.vehicle is None else Vehicle.model_validate_json(args.vehicle.read_text(encoding="utf-8"))
        results = evaluate(args.manifest, vehicle)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))

    names, distances, observed, replayed, baselines = zip(*results, strict=True)
    print("Phase 1 drive evaluation | Parameters are illustrative unless independently calibrated")
    print(f"Trips: {len(results)} | Distance: {sum(distances):.3f} km")
    for name, actual, estimate, baseline in zip(names, observed, replayed, baselines, strict=True):
        print(f"{name}: measured {actual:.3f}, replay {estimate:.3f}, fixed baseline {baseline:.3f} kWh")
    for label, estimates in (("Replay", replayed), ("Fixed baseline", baselines)):
        mae, bias, percentage = metrics(observed, estimates)
        relative = "undefined" if percentage is None else f"{percentage:.1f}%"
        print(f"{label}: MAE {mae:.3f} kWh | bias {bias:+.3f} kWh | median absolute percentage error {relative}")
    zero_count = observed.count(0)
    if zero_count:
        print(f"Zero-energy trips omitted from percentage error only: {zero_count}")


if __name__ == "__main__":
    main()

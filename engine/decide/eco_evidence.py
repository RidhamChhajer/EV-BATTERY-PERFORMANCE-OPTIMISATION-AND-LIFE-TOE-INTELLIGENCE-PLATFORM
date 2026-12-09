"""Field acceptance rule and reproducible sensitivity summaries for eco-driving."""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path
from typing import TextIO

import numpy as np
from pydantic import BaseModel

from engine.decide.eco import EcoRequest, EcoStudy

PAIR_COLUMNS = ("group_id", "mission_id", "baseline_kwh", "selected_kwh", "baseline_s", "selected_s",
                "baseline_km", "selected_km")
TRACE_COLUMNS = ("group_id", "mission_id", "strategy", "elapsed_s", "distance_km", "pack_kw", "stop_id")


class Sensitivity(BaseModel):
    label: str
    distance_km: float
    duty_hours: float
    route_savings_pct: float | None = None
    grid_savings_pct: float | None = None
    annual_electricity_inr_saved: float | None = None
    annual_cost_upper_inr_saved: float | None = None
    issue: str | None = None


class PairedEvidence(BaseModel):
    independent_groups: int = 0
    matched_missions: int = 0
    unequal_time_missions: int = 0
    unequal_time_median_savings_pct: float | None = None
    median_savings_pct: float | None = None
    confidence_95_pct: tuple[float, float] | None = None
    status: str = "Awaiting matched field missions"
    input_format: str | None = None


class DriveEvidence(BaseModel):
    study: str
    heldout_bouts: int
    fitted_linear_mdape_pct: float
    physical_mdape_pct: float
    boosted_mdape_pct: float
    boosted_windows_mdape_pct: float
    boosted_bout_target_passed: bool


class CellEvidence(BaseModel):
    temperature_c: float
    profiles: int
    voltage_mae_mv: tuple[float, float]
    temperature_mae_c: tuple[float, float] | None


class EcoArtifact(BaseModel):
    inputs: EcoRequest
    study: EcoStudy
    sensitivities: list[Sensitivity]
    drivetrain: DriveEvidence
    cell_validation: list[CellEvidence] = []
    paired: PairedEvidence


def paired_field_evidence(path: Path | None) -> PairedEvidence:
    if path is None:
        return PairedEvidence()
    with path.open(newline="", encoding="utf-8-sig") as stream:
        return read_field_evidence(stream)


def field_numbers(row: dict, names: tuple[str, ...], line: int) -> list[float]:
    try:
        values = [float(row[name]) for name in names]
    except (TypeError, ValueError) as error:
        raise ValueError(f"CSV ending at line {line} needs numbers in {', '.join(names)}.") from error
    if not np.isfinite(values).all():
        raise ValueError(f"CSV ending at line {line} contains non-finite measurements.")
    return values


def telemetry_pairs(reader):
    # Group interleaved arms while preserving the actual ordering within each arm.
    runs = defaultdict(list)
    group_of = {}
    for row in reader:
        group, mission = field_ids(row, reader.line_num)
        if group_of.setdefault(mission, group) != group:
            raise ValueError(f"Mission {mission} belongs to multiple deployment groups.")
        strategy = row["strategy"].strip()
        if strategy not in ("baseline", "selected"):
            raise ValueError(f"Use baseline or selected at line {reader.line_num}.")
        elapsed, distance, power = field_numbers(row, ("elapsed_s", "distance_km", "pack_kw"), reader.line_num)
        run = runs[mission, strategy]
        if ((not run and (elapsed != 0 or distance != 0)) or
                (run and (not 0 < elapsed - run[-1][0] <= 5 or distance < run[-1][1]))):
            raise ValueError(f"Mission {mission} must start at zero and use ordered samples at most 5 seconds apart with non-decreasing distance.")
        run.append((elapsed, distance, power, row["stop_id"].strip()))

    for mission, group in group_of.items():
        measurements = []
        arrivals = []
        for strategy in ("baseline", "selected"):
            run = runs.get((mission, strategy), [])
            if len(run) < 2 or not run[0][3] or not run[-1][3]:
                raise ValueError(f"Mission {mission} needs both arms and stop IDs at departure and final arrival.")
            t, distance, power, stops = zip(*run, strict=True)
            arrivals.append([(stop, t[i]) for i, stop in enumerate(stops) if stop])
            measurements.append((float(np.trapezoid(power, t) / 3600), t[-1], distance[-1]))
        base, selected = arrivals
        if [stop for stop, _ in base] != [stop for stop, _ in selected]:
            raise ValueError(f"Mission {mission} has different stop sequences in its two arms.")
        equal_stops = all(abs(a - b) <= 1 for (_, a), (_, b) in zip(base, selected, strict=True))
        yield group, mission, tuple(zip(*measurements, strict=True)), equal_stops


def field_ids(row, line):
    if None in row or any(value is None for value in row.values()):
        raise ValueError(f"CSV ending at line {line} has a different number of fields than the header.")
    group, mission = row["group_id"].strip(), row["mission_id"].strip()
    if not group or not mission:
        raise ValueError(f"CSV ending at line {line} needs a group and a mission identifier.")
    return group, mission


def summary_pairs(reader):
    for row in reader:
        group, mission = field_ids(row, reader.line_num)
        values = field_numbers(row, PAIR_COLUMNS[2:], reader.line_num)
        yield group, mission, (values[:2], values[2:4], values[4:]), True


def read_field_evidence(stream: TextIO) -> PairedEvidence:
    """Cluster bootstrap by independent deployment block, keeping matched missions together."""
    reader = csv.DictReader(stream, strict=True)
    try:
        header = [name.removeprefix("\ufeff").strip() for name in reader.fieldnames or []]
        reader.fieldnames = header
        if len(header) == len(PAIR_COLUMNS) and set(header) == set(PAIR_COLUMNS):
            return score_pairs(summary_pairs(reader), "paired mission totals")
        if len(header) == len(TRACE_COLUMNS) and set(header) == set(TRACE_COLUMNS):
            return score_pairs(telemetry_pairs(reader), "stop-timed pack telemetry")
    except csv.Error as error:
        raise ValueError(f"Malformed CSV near line {reader.line_num}.") from error
    raise ValueError("Use the paired mission totals or stop-timed telemetry CSV header.")


def score_pairs(pairs, source: str) -> PairedEvidence:
    groups = defaultdict(list)
    unequal = []
    seen = set()
    for group, mission, ((base_kwh, test_kwh), (base_s, test_s), (base_km, test_km)), equal_stops in pairs:
        if mission in seen:
            raise ValueError(f"Duplicate matched mission {mission}.")
        seen.add(mission)
        measurements = (base_kwh, test_kwh, base_s, test_s, base_km, test_km)
        if not np.isfinite(measurements).all() or min(measurements) <= 0:
            raise ValueError(f"Mission {mission} needs finite positive times, distances and net energies.")
        if abs(base_km - test_km) > 0.005 * base_km:
            raise ValueError(f"Mission {mission} has a distance mismatch above 0.5%.")
        saving = 100 * (1 - test_kwh / base_kwh)
        if not np.isfinite(saving):
            raise ValueError(f"Mission {mission} has an unrepresentable energy ratio.")
        if equal_stops and abs(base_s - test_s) <= 1:
            groups[group].append(saving)
        else:
            unequal.append(saving)
    if not seen:
        raise ValueError("Add at least one matched mission to the CSV.")
    matched = [value for values in groups.values() for value in values]
    fields = dict(input_format=source, independent_groups=len(groups), matched_missions=len(matched), unequal_time_missions=len(unequal),
                  unequal_time_median_savings_pct=float(np.median(unequal)) if unequal else None,
                  median_savings_pct=float(np.median(matched)) if matched else None)
    if len(groups) < 5:
        return PairedEvidence(**fields, status="Fewer than five independent matched field groups")
    rng = np.random.default_rng(42)
    blocks = list(groups.values())
    sampled = [np.median(np.concatenate([blocks[i] for i in rng.integers(len(blocks), size=len(blocks))]))
               for _ in range(5000)]
    low, high = np.percentile(sampled, [2.5, 97.5])
    passed = fields["median_savings_pct"] >= 5 and low > 0
    return PairedEvidence(**fields, confidence_95_pct=(low, high),
                          status="Passed the paired field target" if passed else "Missed the paired field target")

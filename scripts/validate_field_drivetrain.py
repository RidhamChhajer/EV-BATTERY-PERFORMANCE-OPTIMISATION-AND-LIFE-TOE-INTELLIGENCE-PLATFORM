"""Fit on declared training missions and score measured holdout missions and stop segments."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from engine.bus.scenario import Scenario
from engine.drive import wheel_demand
from scripts.validate_carta_drive import PHYSICS, fit_physics, score
from scripts.validate_eco_drivetrain import component_power

KEYS = ["bus_id", "season", "group_id", "mission_id", "segment_id", "split"]
SIGNALS = ["time_s", "speed_kmh", "grade_pct", "ambient_c", "pack_kw"]
FEATURES = ["speed_kmh", "traction_kw", "braking_kw", "ambient_c", "stopped"]
ENERGIES = ["metres", "measured", "fixed", "linear", "prior", "physics", "boosted"]


def load_field_intervals(path: Path) -> pd.DataFrame:
    raw = pd.read_csv(path, usecols=KEYS + SIGNALS, dtype={key: str for key in KEYS})
    if raw.empty or raw.isna().any().any() or not np.isfinite(raw[SIGNALS].to_numpy(dtype=float)).all():
        raise ValueError("Supply finite measurements and all field identifiers on every row.")
    if set(raw.split) != {"train", "holdout"}:
        raise ValueError("Declare both train and holdout rows in the frozen split column.")
    if raw.groupby("group_id").split.nunique().max() != 1:
        raise ValueError("Keep every deployment group entirely in one split.")
    if (raw.groupby("mission_id")[["bus_id", "season", "group_id", "split"]].nunique() > 1).any().any():
        raise ValueError("Use globally unique mission IDs and keep each mission in one deployment group and split.")
    if raw.speed_kmh.lt(0).any():
        raise ValueError("Speed must be non-negative.")
    readings = raw.groupby(["mission_id", "time_s"])[["speed_kmh", "ambient_c", "pack_kw"]].nunique()
    if (readings > 1).any().any():
        raise ValueError("Repeat the same speed, ambient temperature and pack power at shared segment boundaries.")
    chunks = []
    # One row per shared stop sample per adjacent segment preserves each mission interval.
    for keys, frame in raw.groupby(KEYS, sort=False):
        seconds = frame.time_s.to_numpy()
        if len(seconds) < 2 or not np.all(np.diff(seconds) == 1):
            raise ValueError(f"Mission {keys[3]} segment {keys[4]} needs ordered one-second samples.")
        _, metres, wheel_kw = wheel_demand(seconds, frame.speed_kmh, frame.grade_pct, PHYSICS)
        pack = frame.pack_kw.to_numpy()
        chunks.append(pd.DataFrame({
            **dict(zip(KEYS, keys, strict=True)), "bout": keys[3], "second": seconds[:-1],
            "speed_kmh": frame.speed_kmh.to_numpy()[:-1], "metres": metres, "wheel_kw": wheel_kw,
            "ambient_c": frame.ambient_c.to_numpy()[:-1], "observed_kw": (pack[:-1] + pack[1:]) / 2,
        }))
    intervals = pd.concat(chunks, ignore_index=True)
    for mission, run in intervals.groupby("mission_id", sort=False):
        time = np.sort(run.second.to_numpy())
        if time[0] != 0 or not np.all(np.diff(time) == 1):
            raise ValueError(f"Mission {mission} needs complete, non-overlapping segments from zero seconds.")
    return intervals


def segment_inputs(frame: pd.DataFrame, vehicle) -> pd.DataFrame:
    values = frame.assign(
        physics_kw=component_power(frame, vehicle), prior_kw=component_power(frame, PHYSICS),
        traction_kw=frame.wheel_kw.clip(lower=0), braking_kw=-frame.wheel_kw.clip(upper=0),
        stopped=(frame.speed_kmh < 1.609344).astype(float),
    )
    return values.groupby(KEYS).agg(
        seconds=("second", "size"), metres=("metres", "sum"), measured_kw=("observed_kw", "mean"),
        physics_kw=("physics_kw", "mean"), prior_kw=("prior_kw", "mean"), speed_kmh=("speed_kmh", "mean"),
        traction_kw=("traction_kw", "mean"), braking_kw=("braking_kw", "mean"),
        ambient_c=("ambient_c", "mean"), stopped=("stopped", "mean"),
    ).reset_index()


def benchmark_field(path: Path) -> dict:
    data = load_field_intervals(path)
    train, holdout = data[data.split == "train"], data[data.split == "holdout"]
    if train.groupby(["bout", train.second // 60]).size().max() < 30:
        raise ValueError("The training split needs at least one operating window of 30 seconds or more.")
    with threadpool_limits(limits=1):
        vehicle = fit_physics(train, component_power)
        fit, test = segment_inputs(train, vehicle), segment_inputs(holdout, vehicle)
        model = HistGradientBoostingRegressor(max_iter=100, max_leaf_nodes=7, min_samples_leaf=30,
                                             early_stopping=False, random_state=0)
        model.fit(fit[FEATURES], fit.measured_kw - fit.physics_kw)
        test["boosted_kw"] = test.physics_kw + model.predict(test[FEATURES])
    training = fit.assign(measured=fit.measured_kw * fit.seconds / 3600).groupby("mission_id")[["metres", "measured"]].sum()
    km = training.metres.to_numpy() / 1000
    if not np.any(km > 0):
        raise ValueError("Training missions must include a moving bus.")
    rate = float(km @ training.measured / (km @ km))
    for name in ("measured", "prior", "physics", "boosted"):
        test[name] = test[f"{name}_kw"] * test.seconds / 3600
    test["fixed"] = test.metres * Scenario.from_preset("12m").kwh_per_km / 1000
    test["linear"] = test.metres * rate / 1000
    missions = test.groupby(["bus_id", "season", "mission_id"], as_index=False)[ENERGIES].sum()
    mission_score, segment_score = score(missions), score(test)
    metric = "median_absolute_percentage_error"

    def pass_mark(values, model):
        result, baseline = values[model][metric], values["linear"][metric]
        return None if result is None or baseline is None else result <= baseline / 2

    return {
        "split": {name: sorted(frame.mission_id.unique()) for name, frame in (("train", train), ("holdout", holdout))},
        "fitted_linear_kwh_per_km": rate,
        "fitted_vehicle": vehicle.model_dump(),
        "holdout_missions": mission_score,
        "holdout_stop_segments": segment_score,
        "half_error_target": {model: {"missions": pass_mark(mission_score, model), "segments": pass_mark(segment_score, model)}
                              for model in ("physics", "boosted")},
        "holdout_by_bus_and_season": [
            {"bus_id": bus, "season": season, "missions": score(rows),
             "segments": score(test[(test.bus_id == bus) & (test.season == season)])}
            for (bus, season), rows in missions.groupby(["bus_id", "season"])
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("telemetry", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = benchmark_field(args.telemetry)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()

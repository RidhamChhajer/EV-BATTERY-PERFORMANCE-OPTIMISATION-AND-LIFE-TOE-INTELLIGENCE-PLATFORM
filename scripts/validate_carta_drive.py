"""Calibrate and score the Phase 1 replay on one CARTA bus. Run from the project root."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import least_squares
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from engine.bus.scenario import Scenario
from engine.drive import Vehicle, power_flows
from scripts.carta_drive_data import REVISION, load_intervals
from scripts.evaluate_drive import metrics

HOLDOUT_START = "2021-01-13"  # Split by local operating day before extracting fit windows.
FIT_FIELDS = ("drive_efficiency", "drive_loss_at_100_kw", "regen_efficiency", "auxiliary_kw", "heating_kw_per_c")
LOWER = (0.65, 0, 0.30, 0, 0)
UPPER = (0.99, 25, 0.98, 20, 2)
PHYSICS = Vehicle(regen_limit_kw=250)


def electrical_power(frame: pd.DataFrame, vehicle: Vehicle) -> np.ndarray:
    traction, _, loss, recovered, _, heating, cooling = power_flows(
        frame.wheel_kw.to_numpy(), frame.ambient_c.to_numpy(), vehicle,
    )
    return traction + loss - recovered + vehicle.auxiliary_kw + heating + cooling


def fit_physics(train: pd.DataFrame, predict=electrical_power) -> Vehicle:
    windows = train.groupby(["bout", train.second // 60], sort=False).ngroup().to_numpy()
    count = np.bincount(windows)

    def residual(values):
        vehicle = PHYSICS.model_copy(update=dict(zip(FIT_FIELDS, values, strict=True)))
        error = predict(train, vehicle) - train.observed_kw.to_numpy()
        return (np.bincount(windows, weights=error) / count)[count >= 30]

    result = least_squares(residual, (0.9, 1, 0.7, 4, 0.1), bounds=(LOWER, UPPER),
                           loss="soft_l1", f_scale=5)
    if not result.success:
        raise RuntimeError(f"Physical parameter fit failed: {result.message}")
    return Vehicle.model_validate({**PHYSICS.model_dump(), **dict(zip(FIT_FIELDS, result.x, strict=True))})


def minute_windows(frame: pd.DataFrame, vehicle: Vehicle, predict=electrical_power) -> pd.DataFrame:
    intervals = frame.assign(
        minute=frame.second // 60,
        physics_kw=predict(frame, vehicle),
        prior_kw=predict(frame, PHYSICS),
        traction_kw=frame.wheel_kw.clip(lower=0),
        braking_kw=-frame.wheel_kw.clip(upper=0),
        stopped=(frame.speed_kmh < 1.609344).astype(float),
    )
    return intervals.groupby(["day", "bout", "minute"], as_index=False).agg(
        seconds=("second", "size"), metres=("metres", "sum"),
        observed_kw=("observed_kw", "mean"), physics_kw=("physics_kw", "mean"), prior_kw=("prior_kw", "mean"),
        speed_kmh=("speed_kmh", "mean"), traction_kw=("traction_kw", "mean"),
        braking_kw=("braking_kw", "mean"), ambient_c=("ambient_c", "mean"), stopped=("stopped", "mean"),
    )


def score(frame: pd.DataFrame) -> dict:
    summary = {"n": len(frame), "distance_km": round(float(frame.metres.sum()) / 1000, 1),
               "measured_kwh": round(float(frame.measured.sum()), 2)}
    for name in ("fixed", "linear", "prior", "physics", "boosted"):
        mae, bias, mdape = metrics(frame.measured.to_list(), frame[name].to_list())
        summary[name] = {"mae_kwh": round(mae, 4), "bias_kwh": round(bias, 4),
                         "median_absolute_percentage_error": None if mdape is None else round(mdape, 3)}
    return summary


def validate(train: pd.DataFrame, holdout: pd.DataFrame, vehicle: Vehicle, predict=electrical_power) -> dict:
    training = minute_windows(train, vehicle, predict)
    testing = minute_windows(holdout, vehicle, predict)
    features = ["speed_kmh", "traction_kw", "braking_kw", "ambient_c", "stopped"]
    fit = training.seconds >= 30
    residual = training.loc[fit, "observed_kw"] - training.loc[fit, "physics_kw"]
    boosted = HistGradientBoostingRegressor(max_iter=100, max_leaf_nodes=7, min_samples_leaf=30,
                                           early_stopping=False, random_state=0)
    # Keep the residual benchmark independent of the held-out days.
    boosted.fit(training.loc[fit, features], residual)
    testing["boosted_kw"] = testing.physics_kw + boosted.predict(testing[features])
    for name in ("observed", "physics", "prior", "boosted"):
        column = "measured" if name == "observed" else name
        testing[column] = testing[f"{name}_kw"] * testing.seconds / 3600

    # Least-squares, zero-intercept linear energy baseline fit to whole training bouts.
    train_bouts = train.groupby("bout").agg(metres=("metres", "sum"), kw_seconds=("observed_kw", "sum"))
    distances = train_bouts.metres.to_numpy() / 1000
    rate = float(distances @ (train_bouts.kw_seconds.to_numpy() / 3600) / (distances @ distances))
    testing["linear"] = testing.metres / 1000 * rate
    testing["fixed"] = testing.metres / 1000 * Scenario.from_preset("12m").kwh_per_km

    columns = ["seconds", "metres", "measured", "fixed", "linear", "prior", "physics", "boosted"]
    bouts = testing.groupby(["day", "bout"])[columns].sum()
    windows = testing.groupby(["day", "bout", testing.minute // 5])[columns].sum()
    windows = windows[(windows.seconds == 300) & (windows.metres >= 500)]
    days = testing.groupby("day")[columns].sum()
    if windows.empty:
        raise ValueError("Holdout has no complete, moving five-minute windows.")
    bout_score, window_score = score(bouts), score(windows)
    metric = "median_absolute_percentage_error"
    target = {name: {
        "bouts_at_most_half_fitted_linear": bout_score[name][metric] <= bout_score["linear"][metric] / 2,
        "five_minute_windows_at_most_half_fitted_linear": window_score[name][metric] <= window_score["linear"][metric] / 2,
    } for name in ("physics", "boosted")}
    return {
        "study": "CARTA BYD 751, one bus; operating bouts inferred from telemetry, no scheduled trip or stop identifiers",
        "telemetry_revision": REVISION, "training_days": sorted(train.day.unique()),
        "holdout_days": sorted(holdout.day.unique()), "fitted_linear_kwh_per_km": round(rate, 6),
        "temperature_c": {split: [round(float(frame.ambient_c.min()), 1), round(float(frame.ambient_c.max()), 1)]
                          for split, frame in (("training", train), ("holdout", holdout))},
        "training_bouts": int(train.bout.nunique()),
        "holdout_operating_bouts": bout_score,
        "holdout_5_min_windows": window_score,
        "holdout_days_summary": score(days),
        "accuracy_target_on_available_groups": target,
        "fitted_vehicle": vehicle.model_dump(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/drive_phase1"))
    parser.add_argument("--output", type=Path, help="Write the Phase 1 result JSON to this path.")
    args = parser.parse_args()
    intervals = load_intervals(args.data_dir, PHYSICS)
    train = intervals[intervals.day < HOLDOUT_START]
    holdout = intervals[intervals.day >= HOLDOUT_START]
    if train.empty or holdout.empty:
        parser.error("Both the training and chronological holdout need operating bouts.")
    try:
        with threadpool_limits(limits=1):
            vehicle = fit_physics(train)
            result = validate(train, holdout, vehicle)
    except ValueError as error:
        parser.error(str(error))
    output = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()

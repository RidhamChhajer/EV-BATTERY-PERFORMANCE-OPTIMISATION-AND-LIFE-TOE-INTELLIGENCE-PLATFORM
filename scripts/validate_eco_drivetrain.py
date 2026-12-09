"""Benchmark component-map aggregate power on the original CARTA chronological split."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from threadpoolctl import threadpool_limits

from engine.eco_drive import Limits, drivetrain
from scripts.carta_drive_data import load_intervals
from scripts.validate_carta_drive import HOLDOUT_START, PHYSICS, fit_physics, validate


def component_power(frame, vehicle):
    motor, *_ = drivetrain(frame.wheel_kw.to_numpy(), frame.speed_kmh.to_numpy() / 3.6, vehicle,
                           Limits(motor_kw=500, regen_kw=250), 1.0)
    air = frame.ambient_c.to_numpy()
    return (motor + vehicle.auxiliary_kw
            + np.maximum(vehicle.heating_setpoint_c - air, 0) * vehicle.heating_kw_per_c
            + np.maximum(air - vehicle.cooling_setpoint_c, 0) * vehicle.cooling_kw_per_c)


def benchmark(data_dir: Path) -> dict:
    intervals = load_intervals(data_dir, PHYSICS)
    train, holdout = intervals[intervals.day < HOLDOUT_START], intervals[intervals.day >= HOLDOUT_START]
    if train.empty or holdout.empty:
        raise ValueError("The chronological split needs training and held-out operating bouts.")
    with threadpool_limits(limits=1):
        vehicle = fit_physics(train, component_power)
        result = validate(train, holdout, vehicle, component_power)
    result["scope"] = ("Only aggregate pack-terminal power was measured. Component losses, cabin cooling, "
                       "doors and passenger load remain assumed. The residual is an offline energy benchmark.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/drive_phase1"))
    parser.add_argument("--output", type=Path, default=Path("engine/artifacts/eco_drivetrain.json"))
    args = parser.parse_args()
    result = benchmark(args.data_dir)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()

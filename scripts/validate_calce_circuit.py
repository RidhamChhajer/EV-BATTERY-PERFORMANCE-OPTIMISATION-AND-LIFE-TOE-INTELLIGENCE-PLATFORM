"""Fit CALCE A123 OCV/DST on cell 007 and score complete US06/FUDS profiles on cells 007 and 008."""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares
from threadpoolctl import threadpool_limits

from engine.cell.circuit import CellFit, current_response, thermal_response
from scripts.calce_a123 import OCV_FILES, at_temperature, ocv_branches, profile

FIELDS = ("r0_ohm", "r0_low_soc_ohm", "rp_ohm", "tau_s", "hysteresis_per_soc")
START = (0.035, 0.04, 0.02, 20, 12)
BOUNDS = ((0.001, 0, 0.0002, 0.2, 0), (0.2, 0.4, 0.3, 500, 150))
HEAT_CAPACITY_J_PER_K = 75  # Approximation: 76 g cell and specific heat near 1 kJ/(kg K).


def arrays(trace):
    return tuple(trace[name].to_numpy() for name in ("time", "current", "soc"))


def fit_electrical(temperature, branches, trace):
    capacity, discharge, charge = branches
    base = CellFit(temperature_c=temperature, capacity_ah=capacity, ocv_discharge_v=discharge,
                   ocv_charge_v=charge, **dict(zip(FIELDS, START, strict=True)))
    time, current, soc = arrays(trace)
    observed = trace.voltage.to_numpy()
    # Fit over the well-observed interior. Full-profile and interior error are both reported.
    interior = (soc >= 0.05) & (soc <= 0.98)
    if interior.sum() < 60:
        raise ValueError(f"Not enough DST coverage at {temperature} C.")

    def error(theta):
        candidate = base.model_copy(update=dict(zip(FIELDS, theta, strict=True)))
        predicted, _ = current_response(candidate, time, current, soc)
        return (predicted - observed)[interior]

    optimized = least_squares(error, START, bounds=BOUNDS, loss="soft_l1", f_scale=0.025)
    if not optimized.success:
        raise RuntimeError(f"Circuit fit failed at {temperature} C: {optimized.message}")
    return CellFit.model_validate({**base.model_dump(), **dict(zip(FIELDS, optimized.x, strict=True))})


def thermal_input(trace, heat):
    if "temperature" not in trace:
        return None
    observed = trace.temperature.to_numpy()
    present = np.flatnonzero(np.isfinite(observed))
    if len(present) < 60:
        return None
    start = int(present[0])
    # The files have one cell temperature channel and no simultaneous chamber air channel.
    # Use the starting cell reading as the ambient proxy after the preceding rest.
    return trace.time.to_numpy()[start:], heat[start:], observed[start:]


def thermal_error(inputs, conductance):
    time, heat, observed = inputs
    forecast = thermal_response(time, heat, observed[0], observed[0], HEAT_CAPACITY_J_PER_K, conductance)
    known = np.isfinite(observed)
    return (forecast - observed)[known]


def score(error, scale=1):
    if not len(error):
        return None
    return {"n": len(error), "mae": round(float(np.mean(np.abs(error))) * scale, 3),
            "rmse": round(float(np.sqrt(np.mean(error**2))) * scale, 3),
            "bias": round(float(np.mean(error)) * scale, 3)}


def run(root: Path) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    jobs = [(temperature, cell, ocv) for temperature in OCV_FILES
            for cell, ocv in (("007", True), ("007", False), ("008", False))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        tables = dict(zip(jobs, pool.map(lambda j: at_temperature(root, j[0], j[1], ocv=j[2]), jobs), strict=True))
    fits, thermal_training = {}, []
    for temperature in OCV_FILES:
        branches = ocv_branches(tables[temperature, "007", True])
        train = profile(tables[temperature, "007", False], "DST", branches[0])
        fit = fit_electrical(temperature, branches, train)
        fits[temperature] = fit
        _, heat = current_response(fit, *arrays(train))
        inputs = thermal_input(train, heat)
        if inputs is not None:
            thermal_training.append(inputs)
    if not thermal_training:
        raise ValueError("No usable cell temperature channel in the training profiles.")
    thermal = least_squares(lambda x: np.concatenate([thermal_error(inputs, x[0]) for inputs in thermal_training]),
                            [0.1], bounds=([0.005], [2]), loss="soft_l1", f_scale=0.5)
    if not thermal.success:
        raise RuntimeError(f"Thermal fit failed: {thermal.message}")
    conductance = float(thermal.x[0])

    holdout, unavailable = [], []
    for temperature, fit in fits.items():
        for cell in ("007", "008"):
            for name in ("US06", "FUDS"):
                try:
                    trace = profile(tables[temperature, cell, False], name, fit.capacity_ah)
                except ValueError as error:
                    unavailable.append({"temperature_c": temperature, "cell": cell, "profile": name, "reason": str(error)})
                    continue
                time, current, soc = arrays(trace)
                predicted, heat = current_response(fit, time, current, soc)
                errors = predicted - trace.voltage.to_numpy()
                inputs = thermal_input(trace, heat)
                holdout.append({"temperature_c": temperature, "cell": cell, "profile": name,
                                "voltage_mv": score(errors, 1000),
                                "voltage_5_to_98_soc_mv": score(errors[(soc >= 0.05) & (soc <= 0.98)], 1000),
                                "cell_temperature_c": None if inputs is None else score(thermal_error(inputs, conductance))})
    return {"source": "https://calce.umd.edu/data", "fit": "A1-007 low-current OCV and DST; US06 and FUDS held out",
            "fits": [fit.model_dump() for fit in fits.values()],
            "thermal": {"heat_capacity_j_per_k": HEAT_CAPACITY_J_PER_K, "conductance_w_per_k": conductance,
                        "ambient_proxy": "first measured cell temperature in each profile"},
            "holdout": holdout, "unavailable_holdout": unavailable}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/drive_phase2"))
    parser.add_argument("--output", type=Path, default=Path("engine/artifacts/drive_phase2_calce.json"))
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        result = run(args.data_dir)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Wrote {args.output} with {len(result['holdout'])} held-out profiles.")
    for temperature in OCV_FILES:
        rows = [row for row in result["holdout"] if row["temperature_c"] == temperature]
        if rows:
            values = [row["voltage_mv"]["rmse"] for row in rows]
            temps = [row["cell_temperature_c"]["rmse"] for row in rows if row["cell_temperature_c"]]
            thermal = f"{min(temps):.2f}–{max(temps):.2f} C" if temps else "unavailable"
            print(f"{temperature:>3} C: voltage RMSE {min(values):.1f}–{max(values):.1f} mV; cell temperature RMSE {thermal}")


if __name__ == "__main__":
    main()

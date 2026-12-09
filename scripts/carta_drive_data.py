"""Prepare a public CARTA bus telemetry snapshot for the Phase 1 experiment."""
from __future__ import annotations

import gzip
import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from scipy.ndimage import gaussian_filter1d, map_coordinates

from engine.drive import Vehicle, wheel_demand

REVISION = "317442a999e9394058c9e9f36ce12a2517eec6bf"
MEMBER = "BYD751_2021-01-06-0000_2021-01-16-0000.csv"
ARCHIVE = f"https://raw.githubusercontent.com/hdemma/hdemma.github.io/{REVISION}/files/notebooks/Micro_Prediction_Models/Data/{Path(MEMBER).stem}.rar"
TERRAIN = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
WEATHER = ("https://archive-api.open-meteo.com/v1/archive?latitude=35.05&longitude=-85.27"
           "&start_date=2021-01-06&end_date=2021-01-16&hourly=temperature_2m&timezone=UTC&models=era5")
TELEMETRY = {
    "Time ISO": "stamp",
    "Dashboard - Speed [mi/h]": "mph",
    "Analysis - other - Power [kW]": "kw",
    "GPS - GPS position Latitude": "lat",
    "GPS - GPS position Longitude": "lon",
}


def fetch(url: str, path: Path) -> None:
    if path.is_file():
        return
    partial = path.with_suffix(path.suffix + ".part")
    with requests.get(url, timeout=(15, 60), stream=True) as response:
        response.raise_for_status()
        with partial.open("wb") as output:
            for chunk in response.iter_content(256 * 1024):
                output.write(chunk)
    partial.replace(path)


def prepare_sources(root: Path) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    source = root / "BYD751_2021.csv"
    if not source.exists():
        archive = root / "BYD751_2021.rar"
        fetch(ARCHIVE, archive)
        tar = shutil.which("bsdtar") or shutil.which("tar") or r"C:\Windows\System32\tar.exe"
        partial = source.with_suffix(".csv.part")
        with partial.open("wb") as output:
            subprocess.run([tar, "-xOf", str(archive), MEMBER], stdout=output, check=True)
        partial.replace(source)
    weather = root / "weather_era5.json"
    fetch(WEATHER, weather)
    return source, weather


def terrain_elevation(root: Path, latitude: np.ndarray, longitude: np.ndarray) -> np.ndarray:
    """Read the two one-degree terrain tiles covering these Chattanooga traces."""
    elevation = np.empty(len(latitude))
    for lat in np.unique(np.floor(latitude).astype(int)):
        north = f"N{lat:02d}"
        name = f"{north}W086.hgt.gz"
        path = root / name
        fetch(f"{TERRAIN}/{north}/{name}", path)
        grid = np.frombuffer(gzip.decompress(path.read_bytes()), dtype=">i2")
        side = math.isqrt(grid.size)
        selected = np.floor(latitude) == lat
        rows = (lat + 1 - latitude[selected]) * (side - 1)
        cols = (longitude[selected] + 86) * (side - 1)
        elevation[selected] = map_coordinates(grid.reshape(side, side).astype(np.float32), [rows, cols], order=1)
    if (elevation < -100).any():
        raise ValueError("Terrain elevation contains missing values.")
    return elevation


def estimate_grade(distance: np.ndarray, elevation: np.ndarray) -> np.ndarray:
    """Smooth elevation along the path so GPS noise at stops does not create spurious hills."""
    unique_distance, index = np.unique(distance, return_index=True)
    grid = np.arange(0, distance[-1] + 5, 5)
    profile = gaussian_filter1d(np.interp(grid, unique_distance, elevation[index]), sigma=4)
    grade = 100 * np.gradient(profile, 5)
    return np.clip(np.interp(distance, grid, grade), -15, 15)


def load_intervals(root: Path, vehicle: Vehicle) -> pd.DataFrame:
    source, weather_path = prepare_sources(root)
    raw = pd.read_csv(source, usecols=TELEMETRY.keys()).rename(columns=TELEMETRY)
    raw["stamp"] = pd.to_datetime(raw["stamp"], utc=True, format="ISO8601")
    raw = raw.dropna().sort_values("stamp").drop_duplicates("stamp")
    raw = raw[raw.lat.between(34, 36, inclusive="left") & raw.lon.between(-86, -85, inclusive="left")
              & raw.mph.between(0, 65) & raw.kw.between(-350, 350)].copy()
    raw["utc_s"] = raw.stamp.astype("datetime64[ns, UTC]").astype("int64") / 1e9
    raw["day"] = raw.stamp.dt.tz_convert("America/New_York").dt.strftime("%Y-%m-%d")

    active = raw.mph >= 1
    moving_at = raw.utc_s.where(active)
    near_motion = ((raw.utc_s - moving_at.ffill()) <= 60) | ((moving_at.bfill() - raw.utc_s) <= 60)
    # Stationary negative power includes depot charging, which must stay outside a drive replay.
    raw = raw[near_motion & (active | (raw.kw >= -10))].copy()
    raw["bout"] = ((raw.utc_s.diff() > 10) | raw.day.ne(raw.day.shift())).cumsum()
    raw["elevation"] = terrain_elevation(root, raw.lat.to_numpy(), raw.lon.to_numpy())

    weather = json.loads(weather_path.read_text(encoding="utf-8"))["hourly"]
    weather_seconds = pd.to_datetime(weather["time"], utc=True).as_unit("ns").asi8 / 1e9
    parts = []
    for bout, group in raw.groupby("bout", sort=True):
        timestamps = group.utc_s.to_numpy()
        seconds = np.arange(math.ceil(timestamps[0]), math.floor(timestamps[-1]) + 1)
        if len(seconds) < 301:
            continue
        speed = np.interp(seconds, timestamps, group.mph) * 1.609344
        distance = np.r_[0, np.cumsum((speed[:-1] + speed[1:]) / 7.2)]
        if distance[-1] < 2000:
            continue
        elevation = np.interp(seconds, timestamps, group.elevation)
        grade = estimate_grade(distance, elevation)
        _, metres, wheel_kw = wheel_demand(seconds, speed, grade, vehicle)
        observed = np.interp(seconds, timestamps, group.kw)
        parts.append(pd.DataFrame({
            "day": group.day.iloc[0], "bout": bout, "second": seconds[:-1] - seconds[0],
            "metres": metres, "wheel_kw": wheel_kw, "speed_kmh": speed[:-1],
            "ambient_c": np.interp(seconds[:-1], weather_seconds, weather["temperature_2m"]),
            "observed_kw": (observed[:-1] + observed[1:]) / 2,
        }))
    if not parts:
        raise ValueError("No operating bouts survived data quality checks.")
    return pd.concat(parts, ignore_index=True)

"""Read the CALCE A123 low-current and drive-cycle worksheets from the publisher ZIPs."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, is_zipfile

import numpy as np
import pandas as pd
import requests
from openpyxl import load_workbook

BASE = "https://web.calce.umd.edu/batteries/data/"
OCV_FILES = {
    -10: "A123_OCV-10-20120629.zip", 0: "A123_OCV0-20120618.zip", 10: "A123_OCV10-20120611.zip",
    20: "A123_OCV20-20120614.zip", 25: "A123_OCV25-20120905.zip", 30: "A123_OCV30-20120625.zip",
    40: "A123_OCV40-20120627.zip", 50: "A123_OCV50-20120702.zip",
}
PROFILES = {"DST": 8, "US06": 16, "FUDS": 24}
FIELDS = {"Test_Time(s)": "time", "Step_Index": "step", "Current(A)": "current",
          "Voltage(V)": "voltage", "Charge_Capacity(Ah)": "charged_ah", "Discharge_Capacity(Ah)": "discharged_ah"}


def read_workbook(root: Path, filename: str, cell: str) -> pd.DataFrame:
    cache = root / f"{Path(filename).stem}-{cell}.parquet"
    if cache.is_file():
        return pd.read_parquet(cache)
    archive = root / filename
    if not is_zipfile(archive):
        partial = archive.with_suffix(".zip.part")
        with requests.get(BASE + filename, stream=True, timeout=(15, 120)) as response:
            response.raise_for_status()
            with partial.open("wb") as out:
                for block in response.iter_content(1024 * 1024):
                    out.write(block)
        if not is_zipfile(partial):
            raise ValueError(f"CALCE download is not a ZIP: {filename}")
        partial.replace(archive)
    with ZipFile(archive) as z:
        candidates = [name for name in z.namelist() if f"A1-{cell}-" in Path(name).name
                      and name.endswith(".xlsx") and not Path(name).name.startswith("~")
                      and "newprofile" not in name.lower()]
        if len(candidates) != 1:
            raise ValueError(f"Expected one standard XLSX for cell {cell} in {filename}, got {candidates}")
        workbook = load_workbook(BytesIO(z.read(candidates[0])), read_only=True, data_only=True)
        try:
            table = pd.read_excel(workbook, engine="openpyxl", sheet_name=1,
                                  usecols=lambda col: col in FIELDS or str(col).strip().startswith("Temperature (C)"))
        finally:
            workbook.close()
    temps = [c for c in table if str(c).strip().startswith("Temperature (C)")]
    table = table.rename(columns={**FIELDS, **({temps[0]: "temperature"} if temps else {})})
    core = list(FIELDS.values())
    table = table.dropna(subset=core).sort_values("time").drop_duplicates("time")
    table["current"] *= -1  # The Arbin source records discharge as negative.
    table[core + (["temperature"] if temps else [])].to_parquet(cache, index=False)
    return table


def at_temperature(root: Path, temperature: int, cell: str = "007", *, ocv: bool = False) -> pd.DataFrame:
    suffix = "N10" if temperature == -10 else str(temperature)
    filename = OCV_FILES[temperature] if ocv else f"A123_DST-US06-FUDS-{suffix}.zip"
    return read_workbook(root, filename, cell)


def ocv_branches(table: pd.DataFrame) -> tuple[float, tuple, tuple]:
    """Use the longest low-current discharge and charge stages, each normalised by its Ah."""
    stages = table.groupby(table.step.ne(table.step.shift()).cumsum())
    slow = [stage for _, stage in stages if len(stage) > 500 and 0.03 < abs(stage.current.median()) < 0.1]
    d = max((stage for stage in slow if stage.current.median() > 0), key=len)
    c = max((stage for stage in slow if stage.current.median() < 0), key=len)
    dq, cq = d.discharged_ah.to_numpy(), c.charged_ah.to_numpy()
    capacity = float(dq[-1] - dq[0])
    nodes = np.linspace(0, 1, 41)
    d_soc = 1 - (dq - dq[0]) / capacity
    c_soc = (cq - cq[0]) / (cq[-1] - cq[0])
    return capacity, tuple(np.interp(nodes, d_soc[::-1], d.voltage.to_numpy()[::-1])), tuple(np.interp(nodes, c_soc, c.voltage))


def profile(table: pd.DataFrame, name: str, capacity_ah: float) -> pd.DataFrame:
    """Select the full drive profile, retaining its zero-current transitions."""
    matching = np.flatnonzero(table.step.to_numpy() == PROFILES[name])
    if len(matching) < 60:
        raise ValueError(f"Profile {name} is missing or too short.")
    subset = table.iloc[matching[0]:matching[-1] + 1].copy()
    if not subset.step.isin([PROFILES[name], PROFILES[name] + 1]).all():
        raise ValueError(f"Unexpected intermediate steps in {name}.")
    net_ah = subset.discharged_ah - subset.charged_ah
    subset["soc"] = (1 - (net_ah - net_ah.iloc[0]) / capacity_ah).clip(0, 1)
    return subset.reset_index(drop=True)

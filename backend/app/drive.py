"""Authenticated depot case study, schedule comparison and matching PDF."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from backend.app.auth import require_user
from backend.app.config import get_settings
from backend.app.errors import ApiError
from backend.app.service import LRUCache
from engine.bus.scenario import Scenario
from engine.cell.circuit import CellModel, load_cell_model
from engine.decide.depot import DepotOption
from engine.decide.depot_study import DepotTrial, compare_options, scheduled_option, study_route
from engine.drive import Vehicle, demo_route

router = APIRouter(prefix="/api/v1/drive", tags=["drive"], dependencies=[Depends(require_user)])


@dataclass(frozen=True)
class DriveLever(DepotTrial):
    label: str


class DriveSensitivity(BaseModel):
    label: str
    distance_km: float
    duty_hours: float
    trial: DepotTrial | None
    issue: str | None


class DriveStudy(BaseModel):
    evidence: str
    scenario: Scenario
    score: str
    annual_electricity_savings_inr: float
    baseline: DepotOption
    selected: DepotOption
    candidate_count: int
    rejected_feasibility: int
    rejected_ageing: int
    reserve_fraction: float
    duty_hours: float
    ambient_c: float
    levers: list[DriveLever]
    sensitivities: list[DriveSensitivity]


class DriveSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    charge_start_hour: float = Field(ge=0, lt=24)
    charge_cap_pct: float = Field(ge=40, le=95)


@lru_cache(maxsize=4)
def load_study(directory: str) -> DriveStudy:
    return DriveStudy.model_validate_json((Path(directory) / "drive_phase4_study.json").read_bytes())


@lru_cache(maxsize=4)
def load_fixed_route(directory: str) -> tuple[CellModel, np.ndarray, np.ndarray]:
    study = load_study(directory)
    cell = load_cell_model(Path(directory) / "drive_phase2_calce.json")
    _, dt, power = study_route(study.scenario, demo_route(), Vehicle(), study.ambient_c, 125)
    return cell, dt, power


def study_for_request() -> DriveStudy:
    try:
        return load_study(get_settings().artifact_dir)
    except (OSError, ValueError) as error:
        raise ApiError(503, "drive_study_unavailable", "The depot case study is unavailable on this server.") from error


def evaluate(study: DriveStudy, schedule: DriveSchedule) -> DepotTrial:
    try:
        cell, dt, power = load_fixed_route(get_settings().artifact_dir)
    except (OSError, ValueError, KeyError) as error:
        raise ApiError(503, "drive_model_unavailable", "The depot replay model is unavailable on this server.") from error
    if schedule.charge_cap_pct < study.scenario.soc_min_pct + 10:
        raise ApiError(422, "depot_schedule_infeasible", "The charge cap must be at least 10 points above minimum SOC.")
    scenario = study.scenario.model_copy(update={
        "charge_start_hour": schedule.charge_start_hour, "soc_max_pct": schedule.charge_cap_pct,
    })
    try:
        option = scheduled_option(scenario, cell, dt, power, study.ambient_c)
    except ValueError as error:
        raise ApiError(422, "depot_schedule_infeasible", str(error)) from error
    return compare_options(study.baseline, option, study.reserve_fraction)


async def comparison(request: Request, study: DriveStudy, schedule: DriveSchedule | None) -> DepotTrial:
    if schedule is None:
        return compare_options(study.baseline, study.selected, study.reserve_fraction)
    if (schedule.charge_start_hour, schedule.charge_cap_pct) == (study.selected.charge_start_hour, study.selected.charge_cap_pct):
        return compare_options(study.baseline, study.selected, study.reserve_fraction)
    state = request.app.state
    key = LRUCache.key(schedule, state.model_version)
    hit = state.cache.get(key)
    if hit is not None:
        return hit
    result = await run_in_threadpool(evaluate, study, schedule)
    state.cache.put(key, result)
    return result


@router.get("", response_model=DriveStudy, summary="The reproducible depot-charging case study")
def get_drive_study():
    return study_for_request()


@router.post("/compare", response_model=DepotTrial, summary="Compare a charging schedule on the case study route")
async def compare_drive(schedule: DriveSchedule, request: Request):
    return await comparison(request, study_for_request(), schedule)


@router.post("/report", response_class=Response, summary="Download the depot comparison and case study as a PDF",
             responses={200: {"content": {"application/pdf": {}}, "description": "Depot study PDF"}})
async def report_drive(request: Request, schedule: DriveSchedule | None = None):
    from backend.app.drive_report import build_drive_pdf

    study = study_for_request()
    result = await comparison(request, study, schedule)
    pdf = await run_in_threadpool(build_drive_pdf, study, result, schedule is not None)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="pack-horizon-depot-study.pdf"',
                             "Cache-Control": "no-store"})

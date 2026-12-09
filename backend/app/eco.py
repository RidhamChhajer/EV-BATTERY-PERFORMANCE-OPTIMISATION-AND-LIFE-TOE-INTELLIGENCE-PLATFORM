"""Authenticated eco-drive comparison, exports and fleet what-if forecast."""
from __future__ import annotations

from functools import lru_cache
from io import StringIO
from pathlib import Path
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from backend.app.auth import require_user
from backend.app.config import get_settings
from backend.app.errors import ApiError
from backend.app.schemas import FleetRequest, FleetResponse
from backend.app.service import LRUCache
from engine.cell.circuit import load_cell_model
from engine.cell.drive_cycle import write_trace_csv
from engine.decide.eco import EcoRequest, Evaluation, run_study
from engine.decide.eco_evidence import EcoArtifact, PairedEvidence, read_field_evidence
from engine.decide.fleet import BusSpec, FleetInputError, TraceClass, age_months, fleet_forecast
from engine.decide.replacement import first_crossing
from engine.reference.simulate import trace_reference_curves

router = APIRouter(prefix="/api/v1/drive/eco", tags=["drive"], dependencies=[Depends(require_user)])


class EcoFleetRequest(BaseModel):
    inputs: EcoRequest
    fleet: FleetRequest
    class_id: str


class EcoTraceRequest(BaseModel):
    inputs: EcoRequest
    strategy: Literal["baseline", "selected"] = "selected"


class EcoFieldRequest(BaseModel):
    csv: str = Field(min_length=1, max_length=200_000)


class EcoReportRequest(BaseModel):
    inputs: EcoRequest
    field: EcoFieldRequest


class EcoFleetComparison(BaseModel):
    baseline: FleetResponse
    selected: FleetResponse
    annual_electricity_inr_saved: float
    buses_on_route: int


@lru_cache(maxsize=4)
def load_bundle(directory: str) -> EcoArtifact:
    return EcoArtifact.model_validate_json((Path(directory) / "eco_study.json").read_bytes())


@lru_cache(maxsize=4)
def load_circuit(directory: str):
    return load_cell_model(Path(directory) / "drive_phase2_calce.json")


def bundle() -> EcoArtifact:
    try:
        return load_bundle(get_settings().artifact_dir)
    except (OSError, ValueError) as error:
        raise ApiError(503, "eco_study_unavailable", "The eco-driving study is unavailable on this server.") from error


async def evaluated(request: Request, inputs: EcoRequest):
    state = request.app.state
    key = LRUCache.key(inputs, state.model_version)
    cached = state.cache.get(key)
    if cached is not None:
        return cached
    try:
        circuit = load_circuit(get_settings().artifact_dir)
    except (OSError, ValueError, KeyError) as error:
        raise ApiError(503, "eco_cell_unavailable", "The drive-cycle cell model is unavailable on this server.") from error
    try:
        result = await run_in_threadpool(run_study, inputs, circuit)
    except ValueError as error:
        raise ApiError(422, "eco_route_infeasible", str(error)) from error
    state.cache.put(key, result)
    return result


async def comparison(request: Request, inputs: EcoRequest | None):
    demo = bundle()
    if inputs is None or inputs == demo.inputs:
        return demo
    study, _, _ = await evaluated(request, inputs)
    return demo.model_copy(update={"inputs": inputs, "study": study, "sensitivities": [], "paired": PairedEvidence()})


def field_result(field: EcoFieldRequest) -> PairedEvidence:
    try:
        return read_field_evidence(StringIO(field.csv, newline=""))
    except ValueError as error:
        raise ApiError(422, "eco_field_invalid", str(error)) from error


@router.post("/field", response_model=PairedEvidence, summary="Evaluate matched bus field missions")
def validate_eco_field(field: EcoFieldRequest):
    return field_result(field)


@router.get("", response_model=EcoArtifact, summary="Reproducible eco-driving experiment and evidence")
def eco_example():
    return bundle()


@router.post("/compare", response_model=EcoArtifact, summary="Compare feasible strategies on the supplied timetable")
async def compare_eco(request: Request, inputs: EcoRequest):
    return await comparison(request, inputs)


@router.post("/report", response_class=Response, responses={200: {"content": {"application/pdf": {}}}},
             summary="Download the eco-driving methods and results")
async def report_eco(request: Request, inputs: EcoReportRequest | EcoRequest | None = None):
    from backend.app.eco_report import build_eco_pdf

    field = None
    if isinstance(inputs, EcoReportRequest):
        field = await run_in_threadpool(field_result, inputs.field)
        inputs = inputs.inputs
    artifact = await comparison(request, inputs)
    if field is not None:
        artifact = artifact.model_copy(update={"paired": field})
    data = await run_in_threadpool(build_eco_pdf, artifact)
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="pack-horizon-eco-drive.pdf"', "Cache-Control": "no-store",
    })


@router.post("/trace", response_class=Response, responses={200: {"content": {"text/csv": {}}}},
             summary="Download the full duty SOC, voltage, current, C-rate and cell heat trace")
async def eco_trace(req: EcoTraceRequest, request: Request):
    _, baseline, selected = await evaluated(request, req.inputs)
    result = baseline if req.strategy == "baseline" else selected
    buffer = StringIO(newline="")
    await run_in_threadpool(write_trace_csv, buffer, result.day)
    return Response(buffer.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{req.strategy}-cell-trace.csv"', "Cache-Control": "no-store",
    })


def forecast(req: EcoFleetRequest, baseline: Evaluation, selected: Evaluation, models, version: str) -> EcoFleetComparison:
    fleet = req.fleet
    buses = [BusSpec(b.id, b.class_id, age_months(b.in_service, fleet.as_of), b.pack_price_inr) for b in fleet.buses]
    classes = {cls.id: cls.scenario for cls in fleet.classes}
    count = sum(b.class_id == req.class_id for b in buses)

    def one(evaluation):
        scenario = evaluation.scenario.model_copy(update={"horizon_years": 20})
        curves = trace_reference_curves(scenario, evaluation.day)
        retention = 1 - np.clip(curves.cal_loss + curves.cyc_loss, 0, 1)
        crosses = first_crossing(retention, curves.months, scenario.threshold)
        model = np.array(curves.model_of_row)
        trace = TraceClass({name: crosses[model == name] for name in sorted(set(model))},
                           evaluation.strategy.depot.annual_electricity_inr, curves.reasons)
        result = fleet_forecast({**classes, req.class_id: scenario}, buses, models, fleet.as_of, fleet.forecast_years,
                                {req.class_id: trace})
        return FleetResponse(**result.model_dump(), model_version=version)

    return EcoFleetComparison(baseline=one(baseline), selected=one(selected), buses_on_route=count,
                              annual_electricity_inr_saved=count * (baseline.strategy.depot.annual_electricity_inr
                                                                    - selected.strategy.depot.annual_electricity_inr))


@router.post("/fleet", response_model=EcoFleetComparison, summary="Forecast a roster using the route for one duty class")
async def eco_fleet(req: EcoFleetRequest, request: Request):
    if req.fleet.mode != "prior":
        raise ApiError(400, "invalid_mode", "The fleet forecast supports prior mode.")
    if not any(bus.class_id == req.class_id for bus in req.fleet.buses):
        raise ApiError(422, "eco_fleet_class_empty", "Choose a duty class with at least one bus.")
    cls = next(cls for cls in req.fleet.classes if cls.id == req.class_id)
    try:
        inputs = EcoRequest.model_validate({**req.inputs.model_dump(), "scenario": cls.scenario.model_dump()})
    except ValueError as error:
        raise ApiError(422, "eco_fleet_scenario", "The duty class needs a tariff and a pack price per kWh.") from error
    _, baseline, selected = await evaluated(request, inputs)
    state = request.app.state
    try:
        return await run_in_threadpool(forecast, req, baseline, selected, state.models, state.model_version)
    except FleetInputError as error:
        raise ApiError(422, "fleet_not_forecastable", str(error)) from error

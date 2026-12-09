import csv
from io import StringIO
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from engine.cell.circuit import load_cell_model
from engine.decide.eco import demo_request, run_study
from engine.decide.eco_evidence import TRACE_COLUMNS, paired_field_evidence, read_field_evidence
from engine.eco_drive import Leg, Limits, controls
from engine.drive import Vehicle

ARTIFACTS = Path("engine/artifacts")


def test_speed_profiles_fit_distance_timetable_and_jerk():
    leg = Leg(distance_m=480, drive_s=55, dwell_s=10, grade_pct=1.5)
    limits = Limits()
    choices = controls(leg, Vehicle(), limits, 1.0, "optimised")
    assert choices and any(arc.segment.coast_seconds > 0 for arc in choices)
    for arc in choices:
        segment = arc.segment
        assert len(arc.power) == 65
        assert segment.distance_m == pytest.approx(480)
        assert segment.peak_jerk_mps3 <= limits.jerk_mps3
        assert segment.peak_kmh <= leg.speed_limit_kmh
        assert segment.motor_kw <= limits.motor_kw
        assert segment.regenerative_kwh >= 0
        assert segment.speed_kmh[0] == segment.speed_kmh[-1] == 0


def test_eco_trace_forecast_and_exports():
    with TestClient(create_app()) as client:
        demo = client.get("/api/v1/drive/eco")
        assert demo.status_code == 200
        case = demo.json()
        assert case["study"]["duration_s"] == 195 * 125
        assert not case["drivetrain"]["boosted_bout_target_passed"]
        assert case["paired"]["confidence_95_pct"] is None
        pdf = client.post("/api/v1/drive/eco/report", json=case["inputs"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

        request = case["inputs"]
        request["route"]["repetitions"] = 4
        request["scenario"]["horizon_years"] = 3
        response = client.post("/api/v1/drive/eco/compare", json=request)
        assert response.status_code == 200, response.text
        study = response.json()["study"]
        assert study["duration_s"] == 780
        assert study["baseline"]["segments"][1]["arrival_s"] == study["selected"]["segments"][1]["arrival_s"] == 120
        playback = study["selected"]["playback"]
        assert len(playback["pack_kw"]) == 195
        assert len(playback["soc_pct"]) == len(playback["energy_kwh"]) == 196
        assert playback["energy_kwh"][-1] == pytest.approx(sum(playback["pack_kw"]) / 3600, abs=0.0001)
        assert study["trials"][0]["route_search"]["tested_transitions"] > 0
        assert set(study["selected"]["depot"]["ageing"]) == {"lfp250", "lfpsony"}
        assert study["constant_speed"]["segments"][0]["distance_m"] == pytest.approx(400)
        assert min(study["selected"]["margins"].values()) >= -1e-6
        assert sum(row["annual_score_inr_saved"] for row in study["levers"]) == pytest.approx(study["annual_cost_upper_inr_saved"])

        trace = client.post("/api/v1/drive/eco/trace", json={"inputs": request, "strategy": "selected"})
        assert trace.status_code == 200
        rows = list(csv.DictReader(trace.text.splitlines()))
        assert rows[0]["soc_start_pct"] == rows[-1]["soc_end_pct"]
        assert float(rows[-1]["elapsed_s"]) + float(rows[-1]["duration_s"]) == pytest.approx(86_400)
        assert any(float(row["current_a"]) < 0 for row in rows)
        assert any(float(row["current_a"]) > 0 for row in rows)

        fleet = {"classes": [{"id": "route", "scenario": request["scenario"]}],
                 "buses": [{"id": "bus1", "class_id": "route", "in_service": "2025-04"}],
                 "as_of": "2026-12-01", "forecast_years": 2}
        forecast = client.post("/api/v1/drive/eco/fleet", json={"inputs": request, "fleet": fleet, "class_id": "route"})
        assert forecast.status_code == 200, forecast.text
        comparison = forecast.json()
        assert comparison["buses_on_route"] == 1
        assert comparison["annual_electricity_inr_saved"] == pytest.approx(study["annual_electricity_inr_saved"])
        kmy = 5.12 * request["scenario"]["operating_days_per_year"]
        assert comparison["selected"]["classes"][0]["electricity_cost_per_km"]["value"] == pytest.approx(
            study["selected"]["depot"]["annual_electricity_inr"] / kmy
        )


def test_plug_precool_consumes_metered_energy_on_hot_route():
    request = demo_request()
    route = request.route.model_copy(update={"repetitions": 3, "ambient_c": 39})
    request = request.model_copy(update={"route": route, "scenario": request.scenario.model_copy(update={"horizon_years": 2})})
    study, _, selected = run_study(request, load_cell_model(ARTIFACTS / "drive_phase2_calce.json"))
    assert study.baseline.max_cabin_c > request.cabin_limit_c
    assert study.selected.max_cabin_c <= request.cabin_limit_c
    assert selected.grid_precool_kwh > 0
    assert study.selected.margins["Plug schedule (min)"] >= 0
    assert study.selected.depot.grid_kwh_per_day == pytest.approx(
        selected.day.depot_pack_kwh / request.scenario.charger_efficiency + selected.grid_precool_kwh
    )
    assert np.all(selected.day.soc >= request.scenario.soc_min_pct / 100)


def test_paired_field_bootstrap_keeps_unequal_times_out(tmp_path):
    path = tmp_path / "pairs.csv"
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["group_id", "mission_id", "baseline_kwh", "selected_kwh", "baseline_s",
                         "selected_s", "baseline_km", "selected_km"])
        writer.writerows((f"block-{i}", f"mission-{i}", 100, 92, 600, 600, 10, 10) for i in range(5))
        writer.writerow(["block-1", "slower", 100, 60, 600, 720, 10, 10])
    result = paired_field_evidence(path)
    assert result.status == "Passed the paired field target"
    assert result.matched_missions == 5
    assert result.confidence_95_pct == pytest.approx((8, 8))
    assert result.unequal_time_median_savings_pct == pytest.approx(40)


def test_field_telemetry_checks_intermediate_stops_and_routes(monkeypatch):
    stream = StringIO()
    writer = csv.writer(stream)
    writer.writerow(TRACE_COLUMNS)
    for index in range(6):
        for arm, power in (("baseline", 100), ("selected", 92)):
            times = (0, 5, 10) if index != 5 or arm == "baseline" else (0, 3, 7, 10)
            for t in times:
                stop = "A" if t == 0 else "C" if t == 10 else "B" if t in (3, 5) else ""
                writer.writerow((f"block{index}", f"mission{index}", arm, t, t / 100, power, stop))
    payload = {"csv": stream.getvalue()}
    with TestClient(create_app()) as client:
        response = client.post("/api/v1/drive/eco/field", json=payload)
        assert response.status_code == 200
        result = response.json()
        assert result["matched_missions"] == 5 and result["unequal_time_missions"] == 1
        assert result["confidence_95_pct"] == pytest.approx([8, 8])
        bad = payload["csv"].replace("baseline,5,0.05,100,B", "baseline,5,0.05,100,X", 1)
        assert client.post("/api/v1/drive/eco/field", json={"csv": bad}).status_code == 422

        from backend.app import eco_report
        captured = []
        monkeypatch.setattr(eco_report, "build_eco_pdf", lambda artifact: captured.append(artifact.paired) or b"%PDF")
        inputs = client.get("/api/v1/drive/eco").json()["inputs"]
        pdf = client.post("/api/v1/drive/eco/report", json={"inputs": inputs, "field": payload})
        assert pdf.status_code == 200
        assert captured[0].model_dump(mode="json") == result
        assert client.get("/api/v1/drive/eco").json()["paired"]["matched_missions"] == 0
    with pytest.raises(ValueError, match="header"):
        read_field_evidence(StringIO("junk\n"))


def test_drivetrain_benchmark_scores_whole_heldout_missions_and_stops(tmp_path):
    from scripts.validate_field_drivetrain import KEYS, SIGNALS, benchmark_field

    path = tmp_path / "missions.csv"
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(KEYS + SIGNALS)
        for i in range(4):
            split = "train" if i < 2 else "holdout"
            for j in range(2):
                for second in range(41):
                    speed = min(second, 40 - second) * (1 + i / 10)
                    writer.writerow((f"bus{i}", "winter", f"group{i}", f"mission{i}", j, split,
                                     j * 40 + second, speed, 0, 30, 9 + speed * 0.55))
    report = benchmark_field(path)
    assert report["split"] == {"train": ["mission0", "mission1"], "holdout": ["mission2", "mission3"]}
    assert report["holdout_missions"]["n"] == 2
    assert report["holdout_stop_segments"]["n"] == 4
    assert len(report["holdout_by_bus_and_season"]) == 2
    path.write_text(path.read_text().replace("group2", "group0"), encoding="utf-8")
    with pytest.raises(ValueError, match="deployment group"):
        benchmark_field(path)

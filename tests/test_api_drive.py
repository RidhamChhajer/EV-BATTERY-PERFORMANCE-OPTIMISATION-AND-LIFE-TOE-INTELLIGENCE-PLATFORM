from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_drive_study_and_custom_report_match_the_engine():
    with TestClient(create_app()) as client:
        study = client.get("/api/v1/drive").json()
        assert study["scenario"]["km_per_day"] == 160
        assert study["candidate_count"] == 204
        assert study["sensitivities"][-1]["trial"] is None
        saved = {key: study["selected"][key] for key in ("charge_start_hour", "charge_cap_pct")}
        selected = client.post("/api/v1/drive/compare", json=saved)
        assert selected.status_code == 200
        assert selected.json()["option"] == study["selected"]
        assert selected.json()["reserve_passed"] and selected.json()["ageing_guard_passed"]

        custom = {"charge_start_hour": 15, "charge_cap_pct": 75}
        evaluated = client.post("/api/v1/drive/compare", json=custom)
        assert evaluated.status_code == 200
        assert evaluated.json()["option"]["charge_start_hour"] == 15
        pdf = client.post("/api/v1/drive/report", json=custom)
        assert pdf.status_code == 200
        assert pdf.headers["content-type"] == "application/pdf"
        assert pdf.content.startswith(b"%PDF")
        assert client.post("/api/v1/drive/report", json=None).content.startswith(b"%PDF")


def test_drive_rejects_infeasible_and_invalid_inputs():
    with TestClient(create_app()) as client:
        comparison = client.post("/api/v1/drive/compare", json={"charge_start_hour": 8, "charge_cap_pct": 75})
        assert comparison.status_code == 422
        assert comparison.json()["error"]["code"] == "depot_schedule_infeasible"
        assert client.post("/api/v1/drive/compare", json={"charge_start_hour": 26, "charge_cap_pct": 75}).status_code == 422


def test_drive_routes_require_authentication(monkeypatch):
    monkeypatch.setenv("EV_AUTH_REQUIRED", "true")
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/drive").status_code == 401
        assert client.post("/api/v1/drive/report").status_code == 401

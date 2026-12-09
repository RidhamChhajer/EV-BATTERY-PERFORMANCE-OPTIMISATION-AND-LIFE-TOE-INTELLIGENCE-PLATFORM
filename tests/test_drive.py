import numpy as np
import pandas as pd
import pytest

from engine.drive import DriveSample, Vehicle, replay
from scripts.carta_drive_data import estimate_grade
from scripts.evaluate_drive import evaluate, metrics
from scripts.replay_drive import demo_route, load_trace
from scripts.validate_carta_drive import FIT_FIELDS, PHYSICS, electrical_power, fit_physics


def sample(time, speed, grade=0):
    return DriveSample(time_s=time, speed_kmh=speed, grade_pct=grade)


def test_acceleration_and_regeneration_balance_kinetic_energy():
    vehicle = Vehicle(curb_mass_kg=10_000, passenger_mass_kg=0, drag_area_m2=0,
                      rolling_coefficient=0, drive_efficiency=0.8, regen_efficiency=0.5,
                      regen_limit_kw=25, auxiliary_kw=0)
    result = replay([sample(0, 0), sample(5, 36), sample(10, 0)], vehicle, 20)

    assert result.distance_km == pytest.approx(0.05)
    assert result.wheel_traction_kwh == pytest.approx(500 / 3600)
    assert result.wheel_braking_kwh == pytest.approx(500 / 3600)
    assert result.drive_loss_kwh == pytest.approx(125 / 3600)
    assert result.recovered_kwh == pytest.approx(125 / 3600)
    assert result.regen_loss_kwh == pytest.approx(125 / 3600)
    assert result.friction_braking_kwh == pytest.approx(250 / 3600)
    assert result.battery_kwh == pytest.approx(500 / 3600)


def test_grade_passengers_drag_and_cooling_raise_demand():
    vehicle = Vehicle()
    flat = [sample(0, 36), sample(5, 36)]
    uphill = [sample(0, 36, 2), sample(5, 36, 2)]
    result = replay(flat, vehicle, 20)
    assert result.battery_kwh < replay(uphill, vehicle, 20).battery_kwh
    assert result.battery_kwh > replay(flat, Vehicle(passenger_mass_kg=0), 20).battery_kwh
    assert result.battery_kwh > replay(flat, Vehicle(drag_area_m2=0), 20).battery_kwh
    assert replay(flat, vehicle, 32).battery_kwh - result.battery_kwh == pytest.approx(4 * 5 / 3600)


def test_stationary_bus_draws_only_auxiliary_and_cooling_energy():
    result = replay([sample(0, 0, 2), sample(5, 0, 2)], Vehicle(), 32)
    assert result.distance_km == 0
    assert result.wheel_traction_kwh == result.recovered_kwh == 0
    assert result.battery_kwh == pytest.approx(8 * 5 / 3600)


@pytest.mark.parametrize("second_time", [0, 6])
def test_replay_rejects_duplicate_timestamps_and_long_gaps(second_time):
    with pytest.raises(ValueError, match="at most 5 seconds"):
        replay([sample(0, 0), sample(second_time, 36)], Vehicle(), 20)


def test_csv_and_built_in_trace(tmp_path):
    route = demo_route()
    csv_path = tmp_path / "route.csv"
    csv_path.write_text("time_s,speed_kmh,grade_pct\n" + "".join(
        f"{s.time_s},{s.speed_kmh},{s.grade_pct}\n" for s in route
    ), encoding="utf-8")

    result = replay(load_trace(csv_path), Vehicle(), 32)
    assert result.distance_km == pytest.approx(1.28)
    assert result.duration_s == 195
    assert result.wheel_braking_kwh == pytest.approx(
        result.recovered_kwh + result.regen_loss_kwh + result.friction_braking_kwh
    )


def test_csv_rejects_invalid_sample(tmp_path):
    csv_path = tmp_path / "invalid.csv"
    csv_path.write_text("time_s,speed_kmh,grade_pct\n0,-1,0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV row 2"):
        load_trace(csv_path)


def test_held_out_manifest_compares_same_trip_with_fixed_baseline(tmp_path):
    trace = tmp_path / "trip.csv"
    trace.write_text("time_s,speed_kmh,grade_pct\n0,36,0\n5,36,0\n", encoding="utf-8")
    manifest = tmp_path / "held_out.csv"
    manifest.write_text("trace,ambient_c,measured_kwh\ntrip.csv,20,0.08\n", encoding="utf-8")
    vehicle = Vehicle(curb_mass_kg=10000, passenger_mass_kg=0, drag_area_m2=0,
                      rolling_coefficient=0, auxiliary_kw=36)
    [result] = evaluate(manifest, vehicle)
    assert result[0] == "trip.csv"
    assert result[1:] == pytest.approx((0.05, 0.08, 0.05, 0.06))

    with manifest.open("a", encoding="utf-8") as output:
        output.write("./trip.csv,20,0.08\n")
    with pytest.raises(ValueError, match="row 3: Duplicate trace"):
        evaluate(manifest, vehicle)


def test_metrics_keep_zero_energy_trips_in_absolute_errors():
    assert metrics([0, 2, -2], [1, 1, -3]) == pytest.approx((1, -1 / 3, 50))
    assert metrics([0], [1]) == (1, 1, None)


def test_grade_uses_distance_even_when_a_stop_has_repeated_positions():
    distance = np.r_[0, 0, np.arange(0, 501, 5)]
    grade = estimate_grade(distance, 200 + 0.04 * distance)
    assert np.allclose(grade[(distance >= 100) & (distance <= 400)], 4, atol=0.01)
    assert np.all(grade >= 0)


def test_physics_fit_recovers_parameters_from_independent_power_cases():
    frame = pd.DataFrame({
        "bout": np.repeat(np.arange(8), 60), "second": np.tile(np.arange(60), 8),
        "wheel_kw": np.repeat([0, 0, 25, 60, 110, -30, -70, -140], 60),
        "ambient_c": np.repeat([0, 12, 7, 9, 0, 12, 9, 7], 60),
    })
    truth = dict(zip(FIT_FIELDS, (0.86, 6, 0.72, 5, 0.3), strict=True))
    frame["observed_kw"] = electrical_power(frame, PHYSICS.model_copy(update=truth))
    fitted = fit_physics(frame)
    assert {name: getattr(fitted, name) for name in FIT_FIELDS} == pytest.approx(truth, abs=0.0001)

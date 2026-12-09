import numpy as np
import pytest

from engine.bus.scenario import Scenario
from engine.cell.circuit import CellFit, CellModel, CellState, current_response, thermal_response
from engine.cell.drive_cycle import build_trace_day
from engine.reference.simulate import reference_curves, trace_reference_curves


@pytest.fixture
def cell_fit():
    return CellFit(temperature_c=25, capacity_ah=1.1, ocv_discharge_v=(3.0, 3.4), ocv_charge_v=(3.04, 3.44),
                   r0_ohm=0.04, r0_low_soc_ohm=0.05, rp_ohm=0.02, tau_s=20, hysteresis_per_soc=10)


def test_circuit_power_balance_and_charge_cap(cell_fit):
    model = CellModel([cell_fit])
    start = CellState(0.9, 25)
    step = model.step_power(start, 2, 5, 25, soc_max=0.9)
    assert step.current_a * step.terminal_v == pytest.approx(2)
    assert step.state.soc == pytest.approx(start.soc - step.current_a * 5 / (1.1 * 3600))
    assert step.state.temperature_c > start.temperature_c
    assert step.state.hysteresis < 0
    capped = model.step_power(start, -3, 5, 25, soc_max=0.9)
    assert capped.current_a == 0
    assert capped.state.soc == start.soc
    limited = model.step_power(start, -100, 1, 25)
    assert limited.terminal_v == pytest.approx(3.6)
    with pytest.raises(ValueError, match="2.0 V limit"):
        model.step_power(start, 69, 1, 25)
    with pytest.raises(ValueError, match="cross the minimum SOC"):
        model.step_power(CellState(0.1, 25), 2, 5, 25, soc_min=0.1)


def test_rc_polarization_and_thermal_response(cell_fit):
    t = np.array([0, 5, 10, 15, 45])
    current = np.array([1, 1, 0, 0, 0])
    soc = np.array([1, 1 - 5 / 3960, 1 - 10 / 3960, 1 - 10 / 3960, 1 - 10 / 3960])
    voltage, heat = current_response(cell_fit, t, current, soc)
    assert voltage[1] < voltage[0] < voltage[2] < voltage[3] < voltage[4]
    assert 0 < heat[-1] < heat[1]
    temp = thermal_response(t, heat, 25, 25, 75, 0.4)
    assert temp[2] > temp[0]
    assert temp[-1] < temp[2]


def test_closed_trace_reuses_two_ageing_models_and_preserves_existing_forecast(cell_fit):
    scenario = Scenario.from_preset(horizon_years=1, soc_max_pct=95)
    before = reference_curves(scenario).cal_loss.copy()
    time = np.full(360, 5.0)
    power = np.tile([30.0, 35.0, -20.0, 25.0], 90)
    day = build_trace_day(scenario, CellModel([cell_fit]), time, power, 25)
    assert day.dt_s.sum() == pytest.approx(86400)
    assert day.soc[0] == pytest.approx(day.soc[-1])
    assert day.drive_pack_kwh == pytest.approx(float(time @ power / 3600))
    assert day.depot_pack_kwh > day.drive_pack_kwh
    assert day.equivalent_full_cycles > day.soc[0] - day.soc.min()
    assert day.c_rate.min() < 0 < day.c_rate.max()
    curves = trace_reference_curves(scenario, day)
    assert curves.cal_loss.shape == (50, 13)
    assert np.isfinite(curves.cal_loss + curves.cyc_loss).all()
    assert set(curves.model_of_row) == {"lfp250", "lfpsony"}
    assert np.array_equal(reference_curves(scenario).cal_loss, before)


def test_trace_rejects_unfinished_depot_charging(cell_fit):
    scenario = Scenario.from_preset(charge_start_hour=4.99, charge_power_kw=2)
    with pytest.raises(ValueError, match="does not restore"):
        build_trace_day(scenario, CellModel([cell_fit]), np.full(100, 5), np.full(100, 35), 25)

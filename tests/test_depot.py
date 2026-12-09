from dataclasses import replace

import numpy as np
import pytest

from engine.bus.scenario import Scenario
from engine.cell.circuit import CellFit, CellModel
from engine.cell.drive_cycle import prepare_trace_day
from engine.decide.depot import ModelOutcome, no_earlier, optimise_depot
from engine.decide.electricity import charging_schedule_cost


def test_interval_bill_weights_taper_by_energy_and_crosses_midnight():
    s = Scenario.from_preset(electricity_tariff="msedcl_ht_ix", charger_efficiency=0.9)
    intervals = [(16.5, 0.5, 9), (17, 0.5, 1), (23.5, 1, 18)]
    expected = (9 * (0.8 * 8.92 + 0.81) + 1 * (1.2 * 8.92 + 0.81) + 18 * (1.1 * 8.92 + 0.81)) / 0.9
    assert charging_schedule_cost(s, intervals) == pytest.approx(expected)
    custom = s.model_copy(update={"electricity_tariff": "custom", "electricity_custom_inr_per_kwh": 10})
    assert charging_schedule_cost(custom, intervals) == pytest.approx(28 / 0.9 * 10)


def test_earlier_p10_or_lower_censored_retention_cannot_improve_an_option():
    optimum = ModelOutcome(12, None, None, 0.77, 0.86, 250000)
    assert no_earlier(replace(optimum, p10_years=13, p50_retention_at_horizon=.87), optimum)
    assert not no_earlier(replace(optimum, p10_years=11), optimum)
    assert not no_earlier(replace(optimum, p50_years=14), optimum)
    assert not no_earlier(replace(optimum, p50_retention_at_horizon=.85), optimum)


def test_depot_selects_a_feasible_lower_bill_without_early_replacement():
    s = Scenario.from_preset(soc_max_pct=75, soc_min_pct=60, horizon_years=1, charge_start_hour=22,
                             battery_cost_per_kwh_inr=12000, electricity_tariff="msedcl_ht_ix")
    cell = CellModel([CellFit(temperature_c=25, capacity_ah=1.1, ocv_discharge_v=(3.0, 3.4),
                             ocv_charge_v=(3.04, 3.44), r0_ohm=0.04, r0_low_soc_ohm=0.05,
                             rp_ohm=0.02, tau_s=20, hysteresis_per_soc=10)])
    dt, kw = np.full(60, 5), np.full(60, 30)
    daily = prepare_trace_day(s, cell, dt, kw, 25)
    night = daily(22)
    daylight = daily(12)
    assert daylight.drive_pack_kwh == night.drive_pack_kwh
    assert daylight.depot_charge_kwh.sum() == pytest.approx(daylight.depot_pack_kwh)
    assert daylight.depot_charge_s[0] == 7 * 3600
    assert np.array_equal(daily(22).soc, night.soc)

    result = optimise_depot(s, cell, dt, kw, 25)
    assert result.selected.annual_electricity_inr < result.baseline.annual_electricity_inr
    assert 9 <= result.selected.charge_start_hour < 17
    assert result.selected.minutes_to_departure > 0
    assert result.selected.equivalent_route_reserve_at_replacement_pct >= 20
    assert result.selected.worst_model_annual_cost_upper_inr < result.baseline.worst_model_annual_cost_upper_inr
    assert all(no_earlier(result.selected.ageing[name], life) for name, life in result.baseline.ageing.items())
    assert result.candidate_count > result.rejected_feasibility + result.rejected_ageing

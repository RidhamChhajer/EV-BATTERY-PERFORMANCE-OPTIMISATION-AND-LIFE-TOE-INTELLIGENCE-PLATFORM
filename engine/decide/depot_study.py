"""Shared fixed-route inputs and comparison logic for the finished depot case study."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from engine.bus.scenario import Scenario
from engine.cell.circuit import CellModel
from engine.cell.drive_cycle import build_trace_day, drive_power
from engine.decide.depot import DepotOption, assess, no_earlier, reserve_at_replacement
from engine.drive import DriveSample, Vehicle, replay


@dataclass(frozen=True)
class DepotTrial:
    option: DepotOption
    reserve_passed: bool
    ageing_guard_passed: bool
    annual_electricity_savings_inr: float


def scheduled_option(s: Scenario, circuit: CellModel, dt, power, ambient: float) -> DepotOption:
    day = build_trace_day(s, circuit, dt, power, ambient)
    if not len(day.depot_charge_kwh) or s.battery_cost_per_kwh_inr is None:
        raise ValueError("The schedule needs depot charge demand and a pack price.")
    return assess(s, day, reserve_at_replacement(s, day), s.pack_kwh * s.battery_cost_per_kwh_inr)


def compare_options(baseline: DepotOption, option: DepotOption, reserve_fraction: float) -> DepotTrial:
    return DepotTrial(
        option=option, reserve_passed=option.equivalent_route_reserve_at_replacement_pct >= 100 * reserve_fraction - 1e-7,
        ageing_guard_passed=all(no_earlier(option.ageing[name], life) for name, life in baseline.ageing.items()),
        annual_electricity_savings_inr=baseline.annual_electricity_inr - option.annual_electricity_inr,
    )


def study_route(base: Scenario, samples: list[DriveSample], vehicle: Vehicle, ambient_c: float, repetitions: int):
    """Use identical drive power for the baseline and its trial under each study condition."""
    single = replay(samples, vehicle, ambient_c)
    scenario = base.model_copy(update={"km_per_day": single.distance_km * repetitions,
                                       "kwh_per_km": single.battery_kwh / single.distance_km})
    dt, power = drive_power(samples, vehicle, ambient_c)
    return scenario, np.tile(dt, repetitions), np.tile(power, repetitions)

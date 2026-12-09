"""Paper-style report for the eco-driving experiment and its evidence."""
from __future__ import annotations

import io
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, PolyLine, String
from reportlab.platypus import PageBreak, SimpleDocTemplate, Spacer, Table

from backend.app.drive_report import MODELS
from backend.app.report import A4, FULL, MARGIN, P, T2, VOLT, _grid, _Numbered, _page, _styles, mm
from backend.app.report_viz import register_fonts
from engine.decide.eco_evidence import EcoArtifact
from engine.decide.electricity import hhmm


def speed_plot(artifact: EcoArtifact) -> Drawing:
    height, pad = 118, 26
    plot = Drawing(FULL, height)
    study, legs = artifact.study, artifact.inputs.route.legs
    duration = sum(leg.drive_s + leg.dwell_s for leg in legs)
    ymax = max(leg.speed_limit_kmh for leg in legs)
    plot.add(Line(pad, 20, FULL - 4, 20, strokeColor=T2, strokeWidth=0.5))
    plot.add(Line(pad, 20, pad, 101, strokeColor=T2, strokeWidth=0.5))
    plot.add(String(0, 101, "km/h", fontName="MR", fontSize=7, fillColor=T2))
    plot.add(String(FULL - 52, 5, f"{duration} s", fontName="MR", fontSize=7, fillColor=T2))
    for i in range(1, 4):
        plot.add(String(7, 18 + i * 78 / 4, f"{i * ymax / 4:g}", fontName="MR", fontSize=6.5, fillColor=T2))
    for strategy, color in ((study.baseline, T2), (study.selected, VOLT)):
        points = []
        elapsed = 0
        for seg, leg in zip(strategy.segments, legs, strict=True):
            for t, speed in enumerate(seg.speed_kmh):
                points.extend([pad + (elapsed + t) / duration * (FULL - pad - 4), 20 + speed / ymax * 78])
            elapsed += leg.drive_s + leg.dwell_s
        points.extend([FULL - 4, 20])
        plot.add(PolyLine(points, strokeColor=color, strokeWidth=1.2))
    return plot


def build_eco_pdf(artifact: EcoArtifact) -> bytes:
    register_fonts()
    styles = _styles()
    req, study = artifact.inputs, artifact.study
    base, selected = study.baseline, study.selected
    age = lambda value: f"Beyond {req.scenario.horizon_years} yr" if value is None else f"{value:.2f} yr"
    money = lambda value: f"₹{value:,.0f}"

    def p(value, style="p"):
        return P(escape(str(value)), styles[style])

    def table(headers, rows, widths):
        data = [[p(v, "head") for v in headers]] + [[p(v, "cell") for v in row] for row in rows]
        grid = _grid(data, [FULL * w for w in widths], pad=5)
        if isinstance(grid, Table):
            grid.repeatRows = 1
        return grid

    strategies = [base, selected] + ([study.constant_speed] if study.constant_speed else [])
    headers = ["Daily result", "Baseline", "Selected"] + (["Constant cruise"] if study.constant_speed else [])
    compare_rows = [
        ("Battery energy (kWh)", [f"{item.route_kwh:.2f}" for item in strategies]),
        ("Metered grid energy (kWh)", [f"{item.depot.grid_kwh_per_day:.2f}" for item in strategies]),
        ("Plugged-in pre-cooling (kWh)", [f"{item.grid_precool_kwh:.2f}" for item in strategies]),
        ("Annual electricity", [money(item.depot.annual_electricity_inr) for item in strategies]),
        ("Annual cost upper bound", [money(item.depot.worst_model_annual_cost_upper_inr) for item in strategies]),
        ("Range at replacement (km)", [f"{item.range_at_replacement_km:.1f}" for item in strategies]),
        ("Minimum SOC", [f"{item.depot.minimum_soc_pct:.1f}%" for item in strategies]),
        ("Charge start / cap", [f"{hhmm(item.depot.charge_start_hour)} / {item.depot.charge_cap_pct:g}%" for item in strategies]),
        ("Equivalent full cycles", [f"{item.equivalent_full_cycles:.3f}" for item in strategies]),
    ]
    peak = f"Selected settings use {selected.settings.regeneration:.0%} regenerative braking, a {selected.settings.setpoint_c:g} °C setpoint, and {selected.settings.precool_minutes} minutes of plugged-in pre-cooling."
    story = [
        p("PACK HORIZON / DRIVE", "kicker"), p("Eco-driving and depot scheduling", "h1"),
        p("Abstract", "h2"),
        p(f"On the {study.distance_km:g} km timetable ({study.duration_s / 3600:.2f} h), modelled route battery savings were "
          f"{study.route_savings_pct:.2f}% and grid savings were {study.grid_savings_pct:.2f}%. "
          f"Modelled annual electricity savings were {money(study.annual_electricity_inr_saved)} per bus. {study.evidence}"),
        p("Methods", "h2"),
        p("The stop-to-stop search orders stops by distance, represents each admissible speed trajectory as an arc, "
          "and keeps operating labels in 0.5%-pack SOC bins. Arc pre-screening checks timetable, speed, acceleration, "
          "braking, jerk, power and SOC. A throughput and C-rate proxy orders labels. Full finalists replay voltage, current, "
          "SOC and thermal rise through the CALCE-fitted LFP circuit and use both BLAST-Lite ageing models. "
          "The coordinate search screens feasible charge starts by bill per cap, then evaluates finalists using the larger of "
          "the two electricity-plus-pack-cost upper bounds. Pack life beyond the analysis horizon is censored."),
        p(f"Fixed-rate reference: {study.fixed_rate_kwh:.2f} kWh/day at {req.scenario.kwh_per_km:g} kWh/km. "
          f"The bus begins its duty at {hhmm(req.scenario.departure_hour)}. {peak}", "small"),
        p("Equal-timetable comparison", "h2"),
        table(headers, [(name, *values) for name, values in compare_rows],
              [0.34] + [0.66 / len(strategies)] * len(strategies)),
        p("Figure 1. First route repetition. Baseline in grey and selected in gold.", "small"),
        speed_plot(artifact),
        PageBreak(),
        p("Selected segment controls", "h2"),
        table(("Leg", "Arrival (s)", "Peak km/h", "Coast at (m)", "Brake at (m)", "Recovered (kWh)", "Battery (kWh)"),
              [(seg.leg, seg.arrival_s, f"{seg.peak_kmh:.1f}", "—" if seg.coast_start_m is None else f"{seg.coast_start_m:.0f}",
                f"{seg.brake_start_m:.0f}", f"{seg.regenerative_kwh:.3f}", f"{seg.battery_kwh:.3f}")
               for seg in selected.segments], [0.08, 0.14, 0.14, 0.15, 0.15, 0.17, 0.17]),
        p("Constraints and pack ageing", "h2"),
        table(("Constraint margin", "Baseline", "Selected"),
              [(name, f"{base.margins[name]:.2f}", f"{value:.2f}") for name, value in selected.margins.items()],
              [0.52, 0.24, 0.24]),
        Spacer(1, 8),
        table(("Ageing model", "Baseline p10 / p50", "Selected p10 / p50", "Selected pack cost ceiling / yr"),
              [(MODELS.get(name, name), f"{age(base.depot.ageing[name].p10_years)} / {age(base.depot.ageing[name].p50_years)}",
                f"{age(life.p10_years)} / {age(life.p50_years)}", money(life.annual_pack_cost_upper_inr))
               for name, life in selected.depot.ageing.items()], [0.22, 0.26, 0.26, 0.26]),
        p("Both models project a later median replacement." if study.ageing_improved_under_both
          else "A later median replacement was not established under both models.", "small"),
        PageBreak(),
        p("Incremental contribution by lever", "h2"),
        table(("Lever", "Daily battery kWh saved", "Annual electricity saved", "Annual cost ceiling reduction"),
              [(item.stage, f"{item.route_kwh_saved:.2f}", money(item.annual_electricity_inr_saved),
                money(item.annual_score_inr_saved)) for item in study.levers], [0.37, 0.18, 0.21, 0.24]),
    ]
    if artifact.sensitivities:
        story.extend([p("India-condition sensitivities (synthetic)", "h2"),
                      table(("Case", "Duty", "Result"),
                            [(case.label, f"{case.distance_km:.1f} km / {case.duty_hours:.2f} h",
                              case.issue or f"{case.route_savings_pct:.2f}% battery savings")
                             for case in artifact.sensitivities], [0.33, 0.23, 0.44])])
    search = next((trial.route_search for trial in study.trials if trial.route_search is not None), None)
    if search:
        profiles = ", ".join(str(value) for value in search.profiles_per_leg)
        story.append(p(f"Driving search: {profiles} feasible speed profiles by leg, {search.tested_transitions:,} "
                       f"SOC transitions checked and {search.retained_labels:,} labels retained across the duty.", "small"))
    evidence, paired = artifact.drivetrain, artifact.paired
    paired_result = (f" Median savings were {paired.median_savings_pct:.2f}% with a 95% bootstrap interval "
                     f"of {paired.confidence_95_pct[0]:.2f}% to {paired.confidence_95_pct[1]:.2f}%."
                     if paired.confidence_95_pct is not None else "")
    unequal = (f" The {paired.unequal_time_missions} off-timetable pairs had median savings of "
               f"{paired.unequal_time_median_savings_pct:.2f}% and were excluded from the threshold test."
               if paired.unequal_time_missions else "")
    story.extend([
        p("Validation and reproducibility", "h2"),
        p(f"CARTA comparison on {evidence.heldout_bouts} held-out operating bouts. Median absolute percentage errors "
          f"were {evidence.fitted_linear_mdape_pct:.3f}% for the fitted linear baseline, {evidence.physical_mdape_pct:.3f}% "
          f"for the component-based physics model, and {evidence.boosted_mdape_pct:.3f}% after the boosted correction. "
          f"The half-error target {'passed' if evidence.boosted_bout_target_passed else 'was missed'} on the operating bouts. "
          "Component-level and seasonal verification requires bus measurements."),
        p(f"Equal-time field target (R4). {paired.status}. "
          f"Field evidence includes {paired.matched_missions} matched missions in {paired.independent_groups} independent groups."
          f"{paired_result}{unequal}" + (f" Input format: {paired.input_format}." if paired.input_format else "")),
        p("Reproduce the study, this PDF and the pack trace CSVs with python -m scripts.build_eco_study --report-dir out/eco-drive. "
          "See docs/reproducibility.md for the field CSV schema and source data.", "note"),
    ])
    if artifact.cell_validation:
        def span(values):
            return f"{values[0]:.2f} to {values[1]:.2f}" if values else "—"
        story.extend([
            p("CALCE A123 cell holdout", "h2"),
            table(("Chamber temperature", "Dynamic profiles", "Voltage MAE (mV)", "Temperature MAE (°C)"),
                  [(f"{row.temperature_c:g} °C", row.profiles, span(row.voltage_mae_mv), span(row.temperature_mae_c))
                   for row in artifact.cell_validation], [0.25, 0.22, 0.26, 0.27]),
        ])
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=MARGIN, leftMargin=MARGIN, topMargin=24 * mm,
                            bottomMargin=17 * mm, title="Pack Horizon | Eco-driving and depot scheduling")
    doc.header_title = "Eco-driving · Simulation and evidence"
    doc.build(story, onFirstPage=_page, onLaterPages=_page, canvasmaker=_Numbered)
    return buffer.getvalue()

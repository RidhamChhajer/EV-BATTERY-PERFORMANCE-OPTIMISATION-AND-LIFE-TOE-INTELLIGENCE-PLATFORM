"""Render the same depot comparison and study evidence as the Drive page."""
from __future__ import annotations

import io
from xml.sax.saxutils import escape

from reportlab.platypus import PageBreak, SimpleDocTemplate, Spacer

from backend.app.drive import DriveStudy
from backend.app.report import A4, FULL, MARGIN, P, VOLT, _grid, _Numbered, _page, _styles, col, mm
from backend.app.report_viz import register_fonts
from engine.decide.depot_study import DepotTrial
from engine.decide.electricity import hhmm, TARIFFS

MODELS = {"lfp250": "250 Ah prismatic", "lfpsony": "Sony-Murata cylindrical"}


def build_drive_pdf(study: DriveStudy, trial: DepotTrial, custom: bool = False) -> bytes:
    register_fonts()
    styles = _styles()
    base, option = study.baseline, trial.option
    tariff = TARIFFS[study.scenario.electricity_tariff]
    money = lambda n: f"₹{n:,.0f}"
    cap = lambda o: f"{o.charge_cap_pct:g}%"
    window = lambda o: f"{hhmm(o.charge_start_hour)} to {hhmm(o.charge_finish_hour)}"
    age = lambda value: f"Beyond {study.scenario.horizon_years} yr" if value is None else f"{value:.2f} yr"
    label = "Your schedule" if custom else "Selected schedule"

    def paragraph(value, style):
        return P(escape(str(value)), styles[style])

    def table(headers, rows, widths):
        content = [[paragraph(h, "head") for h in headers]]
        content.extend([paragraph(c, "cell") for c in row] for row in rows)
        return _grid(content, [FULL * w for w in widths], pad=5)

    status = (f"Route reserve: {'passed' if trial.reserve_passed else 'below target'}. "
              f"Ageing guard: {'passed under both models' if trial.ageing_guard_passed else 'earlier replacement or lower horizon retention under at least one model'}.")
    story = [
        P("PACK HORIZON / DRIVE", styles["kicker"]),
        paragraph("Depot charging case study", "h1"),
        paragraph(f"Illustrative {study.scenario.km_per_day:g} km duty in {study.duty_hours:.2f} h · "
                  f"{study.scenario.pack_kwh:g} kWh pack · {tariff['financial_year']} · {tariff['label']}", "small"),
        Spacer(1, 10),
        P(col(VOLT, money(abs(trial.annual_electricity_savings_inr))) +
          (" annual electricity savings" if trial.annual_electricity_savings_inr >= 0 else " added annual electricity cost"), styles["h2"]),
        paragraph("Modelled difference per bus and year under the bundled tariff. Synthetic route with an illustrative pack and vehicle.", "small"),
        paragraph("Schedule and cost", "h2"),
        table(("Metric", "Baseline", label), [
            ("Charge window", window(base), window(option)),
            ("Departure SOC cap", cap(base), cap(option)),
            ("Grid draw per operating day", f"{base.grid_kwh_per_day:.2f} kWh", f"{option.grid_kwh_per_day:.2f} kWh"),
            ("Annual electricity", money(base.annual_electricity_inr), money(option.annual_electricity_inr)),
            ("Route reserve at replacement", f"{base.equivalent_route_reserve_at_replacement_pct:.1f}%",
             f"{option.equivalent_route_reserve_at_replacement_pct:.1f}%"),
            ("Upper-bound annual cost score", money(base.worst_model_annual_cost_upper_inr),
             money(option.worst_model_annual_cost_upper_inr)),
        ], (0.42, 0.29, 0.29)),
        paragraph(status, "small"),
        paragraph("Replacement age by model", "h2"),
        table(("Model", "Baseline p10 / p50", f"{label} p10 / p50"), [
            (MODELS.get(name, name), f"{age(life.p10_years)} / {age(life.p50_years)}",
             f"{age(option.ageing[name].p10_years)} / {age(option.ageing[name].p50_years)}")
            for name, life in base.ageing.items()
        ], (0.28, 0.36, 0.36)),
        paragraph("The score uses the larger annual pack-cost bound across the two models. "
                  "For a median beyond the horizon, the horizon supplies the bound and the replacement age remains censored.", "note"),
        PageBreak(),
        paragraph("How the selected plan holds up", "h1"),
        paragraph("The following checks apply to the study's selected schedule. Effects are measured from the baseline for each condition.", "small"),
        paragraph("What each change contributes", "h2"),
        table(("Change", "Annual bill savings", "Route reserve", "Ageing guard"), [
            (lever.label, money(lever.annual_electricity_savings_inr), f"{lever.option.equivalent_route_reserve_at_replacement_pct:.1f}%",
             "Pass" if lever.ageing_guard_passed else "Outside guard")
            for lever in study.levers
        ] + [("Both changes", money(study.annual_electricity_savings_inr),
              f"{study.selected.equivalent_route_reserve_at_replacement_pct:.1f}%", "Pass")], (0.34, 0.25, 0.18, 0.23)),
        paragraph("The standalone savings overlap. The combined row comes from its own replay.", "note"),
        paragraph("Operating sensitivity", "h2"),
        table(("Condition", "Daily duty", "Selected plan"), [
            (row.label, f"{row.distance_km:g} km in {row.duty_hours:.2f} h",
             row.issue if row.trial is None else
             f"{money(row.trial.annual_electricity_savings_inr)}/yr savings; "
             f"{row.trial.option.equivalent_route_reserve_at_replacement_pct:.1f}% reserve"
             f"{'' if row.trial.reserve_passed else ' (below target)'}; "
             f"ageing guard {'passes' if row.trial.ageing_guard_passed else 'fails'}")
            for row in study.sensitivities
        ], (0.32, 0.25, 0.43)),
        paragraph("Method and evidence", "h2"),
        paragraph(f"Search: {study.candidate_count} schedules, {study.rejected_feasibility} infeasible, "
                  f"{study.rejected_ageing} rejected by the ageing guard. "
                  f"Minimum modelled reserve at replacement: {study.reserve_fraction:.0%}.", "small"),
        paragraph("The chronological CARTA holdout missed the whole-bout accuracy target. "
                  "This comparison therefore keeps the route and timetable fixed and evaluates depot charging. "
                  "Cell electrical and temperature checks used held-out CALCE profiles; the pack scaling, climate response and bus duty remain illustrative.", "note"),
        P('<link href="https://smarttransit.ai/energy.html">CARTA telemetry</link> · '
          '<link href="https://calce.umd.edu/data">CALCE cell data</link> · '
          f'<link href="{tariff["url"]}">Bundled tariff source</link>', styles["small"]),
        paragraph("Reproduce from the project root with python -m scripts.build_drive_study.", "note"),
    ]
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                            topMargin=24 * mm, bottomMargin=19 * mm, title="Pack Horizon: depot charging case study",
                            author="Pack Horizon")
    doc.header_title = "Drive · Depot charging"
    doc.build(story, onFirstPage=_page, onLaterPages=_page, canvasmaker=_Numbered)
    return buffer.getvalue()

import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { api, postFile } from '../api/client'
import type { components } from '../api/schema'
import { Async, ErrorState } from '../components/Async'
import { Page } from '../components/Workspace'
import { download } from '../lib/download'
import { seriesOf } from '../lib/fleet/forecast'
import { toFleetRequest } from '../lib/fleet/io'
import { useFleet } from '../state/FleetContext'
import { useScenario } from '../state/ScenarioContext'
import { EcoPlayback, EcoSearch } from './EcoPlayback'
import '../styles/drive.css'

type Artifact = components['schemas']['EcoArtifact']
type Inputs = components['schemas']['EcoRequest']
type Leg = components['schemas']['Leg']
type Study = components['schemas']['EcoStudy']
type Strategy = components['schemas']['Strategy']
type FleetComparison = components['schemas']['EcoFleetComparison']
const MODELS: Record<string, string> = { lfp250: '250 Ah prismatic', lfpsony: 'Sony-Murata cylindrical' }
const money = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 })
const rupees = (value: number) => money.format(value)
const f = (value: number, digits = 1) => value.toFixed(digits)
const editNumber = (value: number | undefined, fallback: number) => Number.isNaN(value) ? '' : value ?? fallback
const clock = (hour: number) => {
  const minutes = Math.round(hour * 60) % 1440
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}
const schedule = (s: Strategy) => `${clock(s.depot.charge_start_hour)}–${clock(s.depot.charge_finish_hour)} · ${s.depot.charge_cap_pct}%`

function SpeedFigure({ result }: { result: Artifact }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const node = canvas.current
    const ctx = node?.getContext('2d')
    if (!node || !ctx) return
    const duration = result.inputs.route.legs.reduce((t, leg) => t + leg.drive_s + (leg.dwell_s ?? 10), 0)
    const css = getComputedStyle(node)
    const color = (variable: string) => css.getPropertyValue(variable).trim()
    const ymax = Math.ceil(Math.max(...result.study.baseline.segments.map((seg) => seg.peak_kmh),
      ...result.inputs.route.legs.map((leg) => leg.speed_limit_kmh ?? 50)) / 10) * 10
    const draw = () => {
      const width = node.clientWidth, height = 208, pixel = window.devicePixelRatio || 1
      node.width = width * pixel
      node.height = height * pixel
      ctx.scale(pixel, pixel)
      const left = 38, right = width - 16, bottom = height - 27, top = 14
      const x = (seconds: number) => left + seconds / duration * (right - left)
      const y = (kmh: number) => bottom - kmh / ymax * (bottom - top)
      ctx.font = '11px system-ui'
      ctx.fillStyle = color('--t2')
      ctx.strokeStyle = color('--line')
      for (let kmh = 0; kmh <= ymax; kmh += ymax / 5) {
        ctx.fillText(f(kmh, 0), 10, y(kmh) + 4)
        ctx.beginPath()
        ctx.moveTo(left, y(kmh))
        ctx.lineTo(right, y(kmh))
        ctx.stroke()
      }
      ctx.fillText('0 s', left, height - 5)
      ctx.textAlign = 'right'
      ctx.fillText(`${duration} s`, right, height - 5)
      ctx.textAlign = 'left'
      for (const [name, shade, dash] of [['baseline', '--t2', [5, 4]], ['selected', '--volt', []]] as const) {
        ctx.strokeStyle = color(shade)
        ctx.lineWidth = 2
        ctx.setLineDash([...dash])
        ctx.beginPath()
        ctx.moveTo(x(0), y(0))
        let start = 0
        result.study[name].segments.forEach((seg, index) => {
          seg.speed_kmh.forEach((v, i) => ctx.lineTo(x(start + i), y(v)))
          const leg = result.inputs.route.legs[index]
          start += leg.drive_s + (leg.dwell_s ?? 10)
          ctx.lineTo(x(start), y(0))
        })
        ctx.stroke()
      }
    }
    const observer = new ResizeObserver(draw)
    observer.observe(node)
    draw()
    return () => observer.disconnect()
  }, [result])
  return (
    <figure className="eco-figure">
      <figcaption>First route repetition · speed (km/h) by elapsed time</figcaption>
      <canvas ref={canvas} role="img" aria-label="Baseline and selected speed at each second. See the segment table for numerical results." />
      <div className="eco-legend"><span>Dashed · Baseline</span><b>Solid · Selected</b></div>
    </figure>
  )
}

function RouteEditor({ example, run, pending }: { example: Inputs; run: (inputs: Inputs) => void; pending: boolean }) {
  const [draft, setDraft] = useState(example)
  const [useCurrent, setUseCurrent] = useState(false)
  const [issue, setIssue] = useState('')
  const { scenario } = useScenario()
  const route = draft.route
  const setRoute = (next: Partial<Inputs['route']>) => setDraft((d) => ({ ...d, route: { ...d.route, ...next } }))
  const updateLeg = (index: number, next: Partial<Leg>) => setRoute({ legs: route.legs.map((leg, i) => i === index ? { ...leg, ...next } : leg) })
  const chosen = { ...draft, scenario: useCurrent ? scenario : draft.scenario }
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (chosen.scenario.electricity_tariff === 'none') {
      setIssue('Choose a tariff in Scenario, or clear the current scenario checkbox to use the route’s saved tariff.')
      return
    }
    setIssue('')
    run(chosen)
  }
  const importInputs = async (file: File) => {
    try {
      const parsed = JSON.parse(await file.text()) as Inputs
      if (!parsed.scenario || !parsed.route?.legs?.length || !Array.isArray(parsed.route.legs)) throw new Error()
      setDraft(parsed)
      setUseCurrent(false)
      setIssue('')
    } catch {
      setIssue('Choose an eco-driving JSON file containing a scenario, route and at least one leg.')
    }
  }
  return (
    <details className="eco-editor">
      <summary>Edit route and run</summary>
      <form onSubmit={submit}>
        <div className="eco-fields">
          <label>Repetitions <input required min="1" max="400" type="number" value={editNumber(route.repetitions, 1)} onChange={(e) => setRoute({ repetitions: e.target.valueAsNumber })} /></label>
          <label>Ambient °C <input required min="-10" max="50" step="0.1" type="number" value={editNumber(route.ambient_c, 32)} onChange={(e) => setRoute({ ambient_c: e.target.valueAsNumber })} /></label>
          <label>Default passenger mass (kg) <input required min="0" max="9000" type="number" value={editNumber(route.vehicle?.passenger_mass_kg, 2000)}
            onChange={(e) => setRoute({ vehicle: { ...(route.vehicle ?? example.route.vehicle!), passenger_mass_kg: e.target.valueAsNumber } })} /></label>
          <label className="eco-check"><input type="checkbox" checked={useCurrent} onChange={(e) => setUseCurrent(e.target.checked)} /> Use current Scenario pack and tariff</label>
        </div>
        <div className="tblwrap">
          <table className="tbl eco-leg-form">
            <thead><tr><th>Leg</th><th>Distance (m)</th><th>Drive (s)</th><th>Dwell (s)</th><th>Grade (%)</th><th>Speed cap (km/h)</th><th>Doors open</th><th /></tr></thead>
            <tbody>{route.legs.map((leg, i) => (
              <tr key={i}>
                <th scope="row">{i + 1}</th>
                {([
                  ['distance_m', 'Distance', 1, 25000, 1, 300], ['drive_s', 'Drive time', 10, 900, 1, 45],
                  ['dwell_s', 'Dwell', 0, 300, 1, 10], ['grade_pct', 'Grade', -15, 15, 0.1, 0],
                  ['speed_limit_kmh', 'Speed cap', 1, 100, 0.1, 50],
                ] as const).map(([key, label, min, max, step, fallback]) => (
                  <td key={key}><input aria-label={`${label}, leg ${i + 1}`} required type="number"
                    value={editNumber(leg[key], fallback)} min={min} max={max} step={step}
                    onChange={(e) => updateLeg(i, { [key]: e.target.valueAsNumber })} /></td>
                ))}
                <td><input aria-label={`Doors open, leg ${i + 1}`} type="checkbox" checked={leg.doors_open_in_dwell ?? true}
                  onChange={(e) => updateLeg(i, { doors_open_in_dwell: e.target.checked })} /></td>
                <td><button className="btn sm" type="button" disabled={route.legs.length <= 1} aria-label={`Remove leg ${i + 1}`}
                  onClick={() => setRoute({ legs: route.legs.filter((_, j) => i !== j) })}>Remove</button></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <div className="eco-actions">
          <button className="btn sm" type="button" disabled={route.legs.length >= 24} onClick={() => setRoute({ legs: [...route.legs, { distance_m: 300, drive_s: 45,
            dwell_s: 10, grade_pct: 0, speed_limit_kmh: 50, doors_open_in_dwell: true }] })}>Add leg</button>
          <label className="btn sm eco-import">Import route JSON<input type="file" accept=".json,application/json" onChange={(e) => {
            const file = e.currentTarget.files?.[0]
            if (file) void importInputs(file)
            e.currentTarget.value = ''
          }} /></label>
          <button className="btn sm" type="button" onClick={() => download('eco-drive-inputs.json',
            new Blob([JSON.stringify(chosen, null, 2)], { type: 'application/json' }))}>Save inputs</button>
          <button className="btn primary" type="submit" disabled={pending}>{pending ? 'Evaluating route…' : 'Run comparison'}</button>
        </div>
        <p className="note">Route JSON also supports limits, per-leg passenger load and one-second recorded speed for each leg.</p>
        {issue && <ErrorState error={new Error(issue)} />}
      </form>
    </details>
  )
}

function FleetWhatIf({ inputs }: { inputs: Inputs }) {
  const { fleet } = useFleet()
  const [id, setId] = useState('')
  const run = useMutation({ mutationFn: () => api.post<FleetComparison>('/drive/eco/fleet', {
    inputs, class_id: id, fleet: toFleetRequest(fleet!),
  }) })
  return (
    <section className="card c12">
      <h2>Fleet what-if</h2>
      <p className="note">Compare this timetable for one roster duty class using its own pack, tariff and bus ages.</p>
      {fleet ? (
        <>
          <div className="eco-actions">
            <select aria-label="Fleet duty class" value={id} onChange={(e) => { setId(e.target.value); run.reset() }}>
              <option value="">Choose a duty class</option>
              {fleet.classes.filter((cls) => fleet.buses.some((bus) => bus.classId === cls.id)).map((cls) =>
                <option key={cls.id} value={cls.id}>{cls.name}</option>)}
            </select>
            <button className="btn sm" disabled={!id || run.isPending} onClick={() => run.mutate()}>{run.isPending ? 'Forecasting…' : 'Compare fleet forecast'}</button>
          </div>
          {run.isError && <ErrorState error={run.error} />}
          {run.data && <FleetRows result={run.data} />}
        </>
      ) : <Link className="btn sm" to="/fleet">Open Fleet roster</Link>}
    </section>
  )
}

function FleetRows({ result }: { result: FleetComparison }) {
  const baseline = seriesOf(result.baseline), selected = seriesOf(result.selected)
  return (
    <>
      <p>{result.buses_on_route} buses modelled on this timetable · {rupees(result.annual_electricity_inr_saved)} annual electricity savings</p>
      <div className="tblwrap"><table className="tbl">
        <thead><tr><th>Financial year</th><th>Baseline replacements</th><th>Selected replacements</th><th>Baseline spend</th><th>Selected spend</th></tr></thead>
        <tbody>{baseline.labels.map((label, i) => (
          <tr key={label}><th scope="row">{label}</th><td>{f(baseline.buses[i], 2)}</td><td>{f(selected.buses[i], 2)}</td>
            <td>{baseline.spend ? rupees(baseline.spend[i]) : '—'}</td>
            <td>{selected.spend ? rupees(selected.spend[i]) : '—'}</td></tr>
        ))}</tbody>
      </table></div>
    </>
  )
}

function Comparisons({ study, years }: { study: Study; years: number }) {
  const labels = [study.baseline.settings.mode === 'recorded' ? 'Recorded replay' : 'Baseline', 'Selected']
  const plans = [study.baseline, study.selected]
  if (study.constant_speed) {
    labels.push('Constant cruise')
    plans.push(study.constant_speed)
  }
  const age = (v?: number | null) => v == null ? `>${years} yr` : `${f(v, 2)} yr`
  const rows: [string, (s: Strategy) => string][] = [
    ['Battery energy per duty', (s) => `${f(s.route_kwh, 2)} kWh`],
    ['Total grid energy per duty', (s) => `${f(s.depot.grid_kwh_per_day, 2)} kWh`],
    ['Grid pre-cooling per duty', (s) => `${f(s.grid_precool_kwh, 2)} kWh`],
    ['Regeneration setting', (s) => `${f(100 * s.settings.regeneration, 0)}%`],
    ['Cabin setpoint · pre-cooling', (s) => `${s.settings.setpoint_c} °C · ${s.settings.precool_minutes ?? 0} min`],
    ['Charge window · cap', schedule],
    ['Minimum SOC', (s) => `${f(s.depot.minimum_soc_pct)}%`],
    ['Range at replacement', (s) => `${f(s.range_at_replacement_km)} km`],
    ['Equivalent full cycles per duty', (s) => f(s.equivalent_full_cycles, 3)],
    ['Peak C-rate · cell heat rise', (s) => `${f(s.peak_c_rate, 2)} C · ${f(s.max_cell_rise_c, 2)} °C`],
    ['Annual electricity', (s) => rupees(s.depot.annual_electricity_inr)],
    ...Object.entries(study.selected.depot.ageing).flatMap(([key]) => [
      [`${MODELS[key] ?? key} · p10 / p50 / p90`, (s: Strategy) => {
        const a = s.depot.ageing[key]
        return `${age(a.p10_years)} / ${age(a.p50_years)} / ${age(a.p90_years)}`
      }],
      [`${MODELS[key] ?? key} · annual pack cost ceiling`, (s: Strategy) => rupees(s.depot.ageing[key].annual_pack_cost_upper_inr)],
    ] as [string, (s: Strategy) => string][]),
    ['Worst-model annual cost ceiling', (s) => rupees(s.depot.worst_model_annual_cost_upper_inr)],
  ]
  return <div className="tblwrap"><table className="tbl">
    <thead><tr><th>Metric</th>{labels.map((label) => <th key={label}>{label}</th>)}</tr></thead>
    <tbody>{rows.map(([label, value]) => <tr key={label}><th scope="row">{label}</th>{plans.map((s, i) => <td key={labels[i]}>{value(s)}</td>)}</tr>)}</tbody>
  </table></div>
}

function ResultView({ example }: { example: Artifact }) {
  const [result, setResult] = useState(example)
  const field = useMutation({ mutationFn: async (file: File) => {
    if (file.size > 200_000) throw new Error('Use the reproducibility command for telemetry files over 200 KB.')
    const csv = await file.text()
    const paired = await api.post<Artifact['paired']>('/drive/eco/field', { csv })
    return { paired, csv, name: file.name }
  } })
  const trial = useMutation({ mutationFn: (inputs: Inputs) => api.post<Artifact>('/drive/eco/compare', inputs),
    onSuccess: (value) => { field.reset(); setResult(value) } })
  const pdf = useMutation({ mutationFn: async () => {
    const body = field.data ? { inputs: result.inputs, field: { csv: field.data.csv } } : result.inputs
    const { blob, filename } = await postFile('/drive/eco/report', body)
    download(filename, blob)
  } })
  const trace = useMutation({ mutationFn: async (strategy: 'baseline' | 'selected') => {
    const { blob, filename } = await postFile('/drive/eco/trace', { inputs: result.inputs, strategy })
    download(filename, blob)
  } })
  const { study, inputs, drivetrain } = result
  const paired = field.data?.paired ?? result.paired
  return (
    <div className="bento drive-study eco-study">
      <section className="card c12 eco-overview">
        <div className="eco-actions">
          {study.selected.playback && <a className="btn primary" href="#eco-simulation">Jump to live simulation</a>}
          <Link className="btn sm" to="/drive">Depot charging study</Link>
          <button className="btn sm" disabled={pdf.isPending || field.isPending} onClick={() => pdf.mutate()}>{pdf.isPending ? 'Building PDF…' : 'Download study PDF'}</button>
          {result !== example && <button className="btn sm" onClick={() => { field.reset(); setResult(example); trial.reset() }}>Restore example results</button>}
        </div>
        {pdf.isError && <ErrorState error={pdf.error} />}
        <p className="drive-context">{f(study.distance_km)} km · {f(study.duration_s / 3600, 2)} h · {study.evidence}</p>
        <div className="eco-kpis">
          <div><div className="kpi">{f(study.route_savings_pct)}%</div><p>Battery energy savings</p></div>
          <div><div className="kpi">{rupees(study.annual_electricity_inr_saved)}</div><p>Annual electricity savings per bus</p></div>
          <div><div className="kpi">{rupees(study.annual_cost_upper_inr_saved)}</div><p>Annual cost ceiling reduction per bus</p></div>
        </div>
        <RouteEditor example={example.inputs} run={trial.mutate} pending={trial.isPending} />
        {trial.isError && <ErrorState error={trial.error} />}
      </section>
      <EcoPlayback key={JSON.stringify(inputs)} result={result} />
      <EcoSearch key={JSON.stringify(inputs)} study={study} />
      <section className="card c7">
        <h2>Same-timetable comparison</h2>
        <Comparisons study={study} years={inputs.scenario.horizon_years ?? 15} />
        <div className="eco-actions">
          <button className="btn sm" disabled={trace.isPending} onClick={() => trace.mutate('baseline')}>Baseline cell CSV</button>
          <button className="btn sm" disabled={trace.isPending} onClick={() => trace.mutate('selected')}>Selected cell CSV</button>
        </div>
        {trace.isPending && <p role="status" className="note">Preparing the full-day battery trace…</p>}
        {trace.isError && <ErrorState error={trace.error} />}
        <p className="note">Fixed-rate baseline · {f(study.fixed_rate_kwh)} kWh per duty{study.fixed_rate_annual_electricity_inr == null ? '' : ` · ${rupees(study.fixed_rate_annual_electricity_inr)} annual electricity`}.</p>
        <p className="note">{study.ageing_improved_under_both ? 'Both models project later median replacement.' : 'The comparison did not establish later median replacement under both ageing models.'}</p>
      </section>
      <section className="card c5">
        <h2>Speed and operating margins</h2>
        <SpeedFigure result={result} />
        <div className="tblwrap"><table className="tbl"><thead><tr><th>Constraint margin</th><th>Baseline</th><th>Selected</th></tr></thead>
          <tbody>{Object.entries(study.selected.margins).map(([key, value]) => <tr key={key}>
            <th scope="row">{key}</th><td>{f(study.baseline.margins[key], 2)}</td><td>{f(value, 2)}</td>
          </tr>)}</tbody>
        </table></div>
      </section>
      <section className="card c12">
        <h2>Stop-to-stop controls</h2>
        <div className="tblwrap"><table className="tbl">
          <thead><tr><th>Leg</th><th>Arrival (s)</th><th>Peak speed (km/h)</th><th>Accel / braking (m/s²)</th>
            <th>Coast / brake point (m)</th><th>Regen (kWh)</th><th>HVAC (kWh)</th><th>Battery (kWh)</th><th>Min SOC</th></tr></thead>
          <tbody>{[study.baseline, study.selected].flatMap((plan, i) => plan.segments.map((seg) => (
            <tr key={`${i}-${seg.leg}`}><th scope="row">{i ? 'Selected' : 'Baseline'} {seg.leg}</th>
              <td>{seg.arrival_s}</td><td>{f(seg.peak_kmh)}</td><td>{f(seg.peak_accel_mps2, 2)} / {f(seg.peak_brake_mps2, 2)}</td>
              <td>{seg.coast_start_m == null ? '—' : f(seg.coast_start_m, 0)} / {f(seg.brake_start_m, 0)}</td>
              <td>{f(seg.regenerative_kwh, 3)}</td><td>{f(seg.hvac_kwh, 3)}</td><td>{f(seg.battery_kwh, 3)}</td><td>{f(seg.minimum_soc_pct ?? 0)}%</td>
            </tr>
          )))}</tbody>
        </table></div>
        <p className="note">Controls and energy show the first repetition. Minimum SOC covers all repetitions.</p>
        <details className="drive-method"><summary>Selected drivetrain losses by leg</summary>
          <div className="tblwrap"><table className="tbl">
            <thead><tr><th>Leg</th><th>Motor (kWh)</th><th>Inverter (kWh)</th><th>Gearbox (kWh)</th><th>Friction braking (kWh)</th></tr></thead>
            <tbody>{study.selected.segments.map((seg) => <tr key={seg.leg}><th scope="row">{seg.leg}</th>
              <td>{f(seg.motor_loss_kwh, 3)}</td><td>{f(seg.inverter_loss_kwh, 3)}</td>
              <td>{f(seg.gearbox_loss_kwh, 3)}</td><td>{f(seg.friction_kwh, 3)}</td></tr>)}</tbody>
          </table></div>
        </details>
      </section>
      <section className="card c7">
        <h2>Contribution by lever</h2>
        <div className="tblwrap"><table className="tbl">
          <thead><tr><th>Search stage</th><th>Battery kWh saved</th><th>Electricity saved / yr</th><th>Cost ceiling reduction / yr</th></tr></thead>
          <tbody>{study.levers.map((item) => <tr key={item.stage}><th scope="row">{item.stage}</th><td>{f(item.route_kwh_saved, 2)}</td>
            <td>{rupees(item.annual_electricity_inr_saved)}</td><td>{rupees(item.annual_score_inr_saved)}</td></tr>)}</tbody>
        </table></div>
      </section>
      <section className="card c5">
        <h2>Validation evidence</h2>
        <p className="note">CARTA · {drivetrain.heldout_bouts} held-out operating bouts. Median error was {f(drivetrain.physical_mdape_pct, 2)}% for the physical model, {f(drivetrain.boosted_mdape_pct, 2)}% with the residual and {f(drivetrain.fitted_linear_mdape_pct, 2)}% for the fitted constant-rate baseline.</p>
        <p className="note">Whole-bout half-error target · {drivetrain.boosted_bout_target_passed ? 'passed' : 'missed'}.</p>
        <p className="note">Paired field savings target · {paired.status}.</p>
        <details className="drive-method">
          <summary>Validate measured field runs</summary>
          <p className="note">Use mission totals or stop-timed pack power from matched baseline and selected runs. The PDF includes the current field result.</p>
          <div className="eco-actions">
            <button className="btn sm" onClick={() => download('field-mission-totals.csv', new Blob([
              'group_id,mission_id,baseline_kwh,selected_kwh,baseline_s,selected_s,baseline_km,selected_km\n',
            ], { type: 'text/csv' }))}>Mission totals template</button>
            <button className="btn sm" onClick={() => download('field-pack-telemetry.csv', new Blob([
              'group_id,mission_id,strategy,elapsed_s,distance_km,pack_kw,stop_id\n',
            ], { type: 'text/csv' }))}>Telemetry template</button>
          </div>
          <label className="eco-check">Measured field CSV <input type="file" accept=".csv,text/csv" disabled={field.isPending} onChange={(e) => {
            const file = e.currentTarget.files?.[0]
            if (file) field.mutate(file)
            e.currentTarget.value = ''
          }} /></label>
          {field.isPending && <p className="note" role="status">Checking matched runs…</p>}
          {field.isError && <ErrorState error={field.error} />}
          {field.data && <div className="eco-actions">
            <span role="status">{field.data.name} · {field.data.paired.input_format}</span>
            <button className="btn sm" onClick={() => { field.reset(); pdf.reset() }}>Clear field results</button>
          </div>}
        </details>
        {paired.input_format && <p className="note">{paired.matched_missions} matched missions across {paired.independent_groups} independent groups.</p>}
        {paired.confidence_95_pct && paired.median_savings_pct != null && <p className="note">
          {paired.matched_missions} matched missions · {f(paired.median_savings_pct, 2)}% median energy savings · 95% interval {f(paired.confidence_95_pct[0], 2)}% to {f(paired.confidence_95_pct[1], 2)}%.
        </p>}
        {paired.unequal_time_missions && paired.unequal_time_median_savings_pct != null ? <p className="note">
          Off-timetable runs · {paired.unequal_time_missions} mission pairs · {f(paired.unequal_time_median_savings_pct, 2)}% median energy savings.
        </p> : null}
        {!!result.cell_validation?.length && <details className="drive-method"><summary>CALCE cell errors by temperature</summary>
          <div className="tblwrap"><table className="tbl">
            <thead><tr><th>Chamber</th><th>Profiles</th><th>Voltage MAE (mV)</th><th>Temperature MAE (°C)</th></tr></thead>
            <tbody>{result.cell_validation.map((row) => <tr key={row.temperature_c}><th scope="row">{row.temperature_c} °C</th>
              <td>{row.profiles}</td><td>{row.voltage_mae_mv.map((n) => f(n, 2)).join('–')}</td>
              <td>{row.temperature_mae_c?.map((n) => f(n, 2)).join('–') ?? '—'}</td></tr>)}</tbody>
          </table></div>
        </details>}
        {!!result.sensitivities.length && <><h3>Synthetic India-condition sensitivity</h3>
          <div className="tblwrap"><table className="tbl">
            <thead><tr><th>Condition</th><th>Battery savings</th><th>Electricity saved / yr</th></tr></thead>
            <tbody>{result.sensitivities.map((item) => <tr key={item.label}><th scope="row">{item.label}</th>
              <td>{item.route_savings_pct == null ? item.issue : `${f(item.route_savings_pct)}%`}</td>
              <td>{item.annual_electricity_inr_saved == null ? '—' : rupees(item.annual_electricity_inr_saved)}</td></tr>)}</tbody>
          </table></div>
        </>}
      </section>
      <FleetWhatIf key={JSON.stringify(inputs)} inputs={inputs} />
    </div>
  )
}

export default function EcoDrive() {
  const example = useQuery({ queryKey: ['eco-drive'], queryFn: ({ signal }) => api.get<Artifact>('/drive/eco', signal), staleTime: Infinity, retry: false })
  return (
    <Page title="Eco-driving" intro="Compare speed, braking, cooling and charging on one stop timetable." scenarioSummary="Optional pack and tariff inputs">
      <Async q={example} h={500}>{(artifact) => <ResultView example={artifact} />}</Async>
    </Page>
  )
}

import { useState, type FormEvent } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, postFile } from '../api/client'
import type { components } from '../api/schema'
import { Async, ErrorState } from '../components/Async'
import { Page } from '../components/Workspace'
import { download } from '../lib/download'
import '../styles/drive.css'

type Study = components['schemas']['DriveStudy']
type Schedule = components['schemas']['DriveSchedule']
type Option = components['schemas']['DepotOption']
type Trial = components['schemas']['DepotTrial']
const MODELS: Record<string, string> = { lfp250: '250 Ah prismatic', lfpsony: 'Sony-Murata cylindrical' }
const money = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 })
const rupees = (value: number) => money.format(value)
const clock = (value: number) => {
  const minutes = Math.round(value * 60) % 1440
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}
const windowText = (option: Option) => `${clock(option.charge_start_hour)} to ${clock(option.charge_finish_hour)}`
const percent = (value: number) => `${value.toFixed(1)}%`

function ChargeBar({ option, variant }: { option: Option; variant: boolean }) {
  const start = option.charge_start_hour, end = option.charge_finish_hour
  const spans = start <= end ? [[start, end]] : [[start, 24], [0, end]]
  return (
    <div className="drive-track" aria-hidden="true">
      <span className="drive-rebate" />
      {spans.map(([from, to]) => <span key={from} className={`drive-slot${variant ? ' drive-slot-selected' : ''}`}
        style={{ left: `${100 * from / 24}%`, width: `${100 * (to - from) / 24}%` }} />)}
    </div>
  )
}

function DepotComparison({ study }: { study: Study }) {
  const { baseline, selected, scenario } = study
  const [time, setTime] = useState(clock(selected.charge_start_hour))
  const [cap, setCap] = useState(String(selected.charge_cap_pct))
  const [active, setActive] = useState<{ schedule: Schedule; trial: Trial } | null>(null)
  const compare = useMutation({
    mutationFn: (schedule: Schedule) => api.post<Trial>('/drive/compare', schedule),
    onSuccess: (trial, schedule) => setActive({ schedule, trial }),
  })
  const pdf = useMutation({ mutationFn: async (schedule: Schedule | null) => {
    const { blob, filename } = await postFile('/drive/report', schedule)
    download(filename, blob)
  } })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const [hours, minutes] = time.split(':').map(Number)
    const chargeCap = Number(cap)
    if (!event.currentTarget.reportValidity() || compare.isPending) return
    if (!Number.isFinite(hours) || !Number.isFinite(minutes) || !Number.isFinite(chargeCap)) return
    pdf.reset()
    compare.mutate({ charge_start_hour: hours + minutes / 60, charge_cap_pct: chargeCap })
  }
  const reset = () => {
    setActive(null)
    setTime(clock(selected.charge_start_hour))
    setCap(String(selected.charge_cap_pct))
    compare.reset()
    pdf.reset()
  }
  const option = active?.trial.option ?? selected
  const saving = active?.trial.annual_electricity_savings_inr ?? study.annual_electricity_savings_inr
  const reservePassed = active?.trial.reserve_passed ?? true
  const ageingPassed = active?.trial.ageing_guard_passed ?? true
  const plan = active ? 'Your schedule' : 'Selected schedule'
  const year = (age: number | null) => age === null ? `Beyond ${scenario.horizon_years} years` : `${age.toFixed(2)} years`
  const rows = [
    ['Charge window', windowText(baseline), windowText(option)],
    ['Departure SOC cap', `${baseline.charge_cap_pct}%`, `${option.charge_cap_pct}%`],
    ['Grid draw per operating day', `${baseline.grid_kwh_per_day.toFixed(2)} kWh`, `${option.grid_kwh_per_day.toFixed(2)} kWh`],
    ['Annual electricity', rupees(baseline.annual_electricity_inr), rupees(option.annual_electricity_inr)],
    ['Route reserve at replacement', percent(baseline.equivalent_route_reserve_at_replacement_pct), percent(option.equivalent_route_reserve_at_replacement_pct)],
    ['Upper-bound annual cost score', rupees(baseline.worst_model_annual_cost_upper_inr), rupees(option.worst_model_annual_cost_upper_inr)],
  ]
  return (
    <div className="bento drive-study">
      <section className="card c8 drive-result" aria-labelledby="drive-bill">
        <p className="drive-context">Synthetic {scenario.km_per_day} km duty · {study.duty_hours.toFixed(2)} h · MSEDCL HT IX</p>
        <h2 id="drive-bill">{saving >= 0 ? 'Annual electricity savings' : 'Added annual electricity cost'}</h2>
        <div className="kpi" aria-live="polite">{rupees(Math.abs(saving))}<small>per bus</small></div>
        {(!reservePassed || !ageingPassed) && <p className="notice">This schedule falls outside the study’s selection criteria.</p>}
        <div className="drive-schedule">
          {[{ item: baseline, label: 'Baseline' }, { item: option, label: plan }].map(({ item, label }) => (
            <div key={label} className="drive-schedule-item">
              <div className="drive-schedule-label"><b>{label}</b><span>{windowText(item)} · {item.charge_cap_pct}% cap</span></div>
              <ChargeBar option={item} variant={label !== 'Baseline'} />
            </div>
          ))}
          <div className="drive-axis" aria-hidden="true"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div>
          <p className="note">Shaded hours mark the bundled tariff’s 09:00 to 17:00 rebate.</p>
        </div>
      </section>

      <section className="card c4" aria-labelledby="drive-test">
        <h2 id="drive-test">Try a charging schedule</h2>
        <p className="sub">The case study keeps the route, departure and charger power fixed.</p>
        <form onSubmit={submit} className="drive-form">
          <label>Charge start <input type="time" value={time} onChange={(e) => setTime(e.target.value)} required /></label>
          <label>SOC cap (%) <input type="number" min={Math.max(40, scenario.soc_min_pct + 10)} max={95}
            step="0.1" value={cap} onChange={(e) => setCap(e.target.value)} required /></label>
          <div className="row2">
            <button type="submit" className="btn primary" disabled={compare.isPending}>{compare.isPending ? 'Evaluating…' : 'Compare schedule'}</button>
            {active && <button type="button" className="btn" onClick={reset} disabled={compare.isPending}>Use selected</button>}
          </div>
        </form>
        {compare.error && <ErrorState error={compare.error} />}
        <div className="row2">
          <button className="btn" onClick={() => pdf.mutate(active?.schedule ?? null)}
            disabled={compare.isPending || pdf.isPending}>{pdf.isPending ? 'Preparing report…' : 'Download PDF report'}</button>
        </div>
        {pdf.error && <ErrorState error={pdf.error} />}
      </section>

      <section className="card c7" aria-labelledby="drive-comparison">
        <h2 id="drive-comparison">Baseline versus {plan.toLowerCase()}</h2>
        <div className="scrollx"><table className="tbl">
          <thead><tr><th scope="col">Metric</th><th scope="col">Baseline</th><th scope="col">{plan}</th></tr></thead>
          <tbody>{rows.map(([name, a, b]) => <tr key={name}><th scope="row">{name}</th><td>{a}</td><td>{b}</td></tr>)}</tbody>
        </table></div>
      </section>

      <section className="card c5" aria-labelledby="drive-age">
        <h2 id="drive-age">Battery replacement</h2>
        <p className="sub">Age when retention reaches {scenario.threshold * 100}% of new capacity.</p>
        <div className="scrollx"><table className="tbl">
          <thead><tr><th scope="col">Model</th><th scope="col">Baseline</th><th scope="col">{plan}</th></tr></thead>
          <tbody>{Object.entries(baseline.ageing).map(([name, b]) => {
            const trial = option.ageing[name]
            return <tr key={name}><th scope="row">{MODELS[name] ?? name}</th>
              <td><small>p10</small> {year(b.p10_years)}<br /><small>p50</small> {year(b.p50_years)}</td>
              <td><small>p10</small> {year(trial.p10_years)}<br /><small>p50</small> {year(trial.p50_years)}</td></tr>
          })}</tbody>
        </table></div>
        <p className={reservePassed && ageingPassed ? 'note' : 'notice'} role="status">
          {reservePassed ? `Meets the ${study.reserve_fraction * 100}% reserve target.` : 'Falls below the reserve target.'}{' '}
          {ageingPassed ? 'Passes the ageing guard under both models.' : 'Falls outside the ageing guard under at least one model.'}
        </p>
      </section>

      <section className="card c12" aria-labelledby="drive-evidence">
        <h2 id="drive-evidence">What changes the selected plan</h2>
        <p className="sub">The checks below use the study’s selected schedule and each condition’s own baseline.</p>
        <div className="drive-evidence">
          <div>
            <h3>One change at a time</h3>
            {study.levers.map((lever) => <div className="row" key={lever.label}>
              <span>{lever.label}<br /><small>{lever.ageing_guard_passed ? 'Passes ageing guard' : 'Outside ageing guard'}</small></span>
              <b>{rupees(Math.abs(lever.annual_electricity_savings_inr))}<br />
                <small>{lever.annual_electricity_savings_inr >= 0 ? 'annual bill savings' : 'added annual cost'}</small></b>
            </div>)}
            <p className="note">The standalone savings overlap. The combined plan has its own replay.</p>
          </div>
          <div>
            <h3>Changing operating conditions</h3>
            {study.sensitivities.map((row) => <div className="row drive-sensitivity" key={row.label}>
              <span>{row.label}</span>
              <b>{row.issue ?? (row.trial && (row.trial.reserve_passed && row.trial.ageing_guard_passed
                ? `${rupees(row.trial.annual_electricity_savings_inr)}/yr savings`
                : [!row.trial.reserve_passed && `${percent(row.trial.option.equivalent_route_reserve_at_replacement_pct)} reserve below target`,
                  !row.trial.ageing_guard_passed && 'Outside ageing guard'].filter(Boolean).join(' · ')))}</b>
            </div>)}
          </div>
        </div>
        <details className="drive-method">
          <summary>Method and assumptions</summary>
          <p className="note">The whole-bout validation missed the energy accuracy target. This study compares charging schedules on a fixed synthetic route. It models cell heat, pack scaling and route reserve.</p>
          <p className="note">{study.candidate_count} schedules checked, {study.rejected_feasibility} ruled out on feasibility and {study.rejected_ageing} on ageing. The cost score uses the larger annual pack cost across both models, using the horizon as an upper bound when the median life goes beyond it.</p>
          <ul className="note">{option.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
        </details>
      </section>
    </div>
  )
}

export default function Drive() {
  const study = useQuery({ queryKey: ['drive-study'], queryFn: ({ signal }) => api.get<Study>('/drive', signal), staleTime: Infinity, retry: false })
  return (
    <Page standalone title="Drive" intro="Compare depot charging schedules on the same electric-bus duty cycle.">
      <div className="eco-actions"><Link className="btn sm" to="/drive/eco">Open eco-driving optimiser</Link></div>
      <Async q={study} h={500}>{(value) => <DepotComparison study={value} />}</Async>
    </Page>
  )
}

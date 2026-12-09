import { useEffect, useMemo, useRef, useState } from 'react'
import type { components } from '../api/schema'

type Artifact = components['schemas']['EcoArtifact']
type Strategy = components['schemas']['Strategy']
type Trace = NonNullable<Strategy['playback']>
const fmt = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 })
const rupees = (value: number) => fmt.format(value)

function secondsLabel(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}

function localHour(hour: number) {
  const m = Math.round(hour * 60) % 1440
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
}

function buildTimeline(plan: Strategy, legs: Artifact['inputs']['route']['legs']) {
  const samples = [{ speed: 0, distance: 0, action: 'At departure', leg: 0 }]
  const stops = [{ distance: 0, time: 0 }]
  let distance = 0
  plan.segments.forEach((segment, index) => {
    const from = distance
    const speeds = segment.speed_kmh
    for (let second = 1; second < speeds.length; second++) {
      const v = speeds[second], previous = speeds[second - 1]
      distance += (v + previous) / 7.2
      const along = distance - from
      let action = 'Cruising'
      if (v <= 0.05) action = 'At stop'
      else if (along >= segment.brake_start_m && v < previous - 0.05) action = 'Braking'
      else if (segment.coast_start_m != null && along >= segment.coast_start_m && along < segment.brake_start_m) action = 'Coasting'
      else if (v > previous + 0.05) action = 'Accelerating'
      else if (v < previous - 0.05) action = 'Slowing'
      samples.push({ speed: v, distance, action, leg: index + 1 })
    }
    stops.push({ distance, time: samples.length - 1 })
    for (let second = 0; second < (legs[index].dwell_s ?? 10); second++) {
      samples.push({ speed: 0, distance, action: 'Dwell', leg: index + 1 })
    }
  })
  return { samples, stops, distance }
}

function BusTrack({ label, trace, active, total, stopDistances, second, highlight }: {
  label: string
  trace: Trace
  active: ReturnType<typeof buildTimeline>['samples'][number]
  total: number
  stopDistances: number[]
  second: number
  highlight?: boolean
}) {
  const power = second === 0 || second === trace.energy_kwh.length - 1 ? 0 : trace.pack_kw[second - 1]
  const regenerated = power < -0.05
  const theme = highlight ? ' optimised' : ''
  return (
    <div className={`eco-bus-track${theme}`}>
      <div className="eco-bus-title"><h3>{label}</h3><span>{active.action}{regenerated ? ' · battery charging from braking' : ''}</span></div>
      <div className="eco-route" aria-hidden="true">
        <div className="eco-road">
          {stopDistances.map((distance, i) => <span key={i} className="eco-stop" style={{ left: `${100 * distance / total}%` }} />)}
          <div className="eco-bus" style={{ left: `${Math.min(100, 100 * active.distance / total)}%` }}><i /><i /></div>
        </div>
      </div>
      <dl className="eco-bus-metrics">
        <div><dt>Speed</dt><dd>{active.speed.toFixed(1)} <small>km/h</small></dd></div>
        <div><dt>Distance</dt><dd>{active.distance.toFixed(0)} <small>m</small></dd></div>
        <div><dt>Battery power</dt><dd className={regenerated ? 'eco-regenerating' : undefined}>{power.toFixed(1)} <small>kW</small></dd></div>
        <div><dt>Net energy used</dt><dd>{trace.energy_kwh[second].toFixed(3)} <small>kWh</small></dd></div>
        <div><dt>State of charge</dt><dd>{trace.soc_pct[second].toFixed(2)} <small>%</small></dd></div>
      </dl>
    </div>
  )
}

export function EcoPlayback({ result }: { result: Artifact }) {
  const baseline = result.study.baseline.playback
  const selected = result.study.selected.playback
  const base = useMemo(() => buildTimeline(result.study.baseline, result.inputs.route.legs), [result])
  const plan = useMemo(() => buildTimeline(result.study.selected, result.inputs.route.legs), [result])
  const duration = base.samples.length - 1
  const [elapsed, setElapsed] = useState(0)
  const clock = useRef(0)
  const [resolution, setResolution] = useState(8)
  const [running, setRunning] = useState(false)
  const [presenting, setPresenting] = useState(false)
  const ref = useRef<HTMLElement>(null)

  useEffect(() => {
    if (!running) return
    let last = performance.now()
    let frame = 0
    const advance = (now: number) => {
      const delta = Math.max(0, Math.min(100, now - last)) * resolution / 1000
      last = now
      clock.current = Math.min(duration, clock.current + delta)
      setElapsed(Math.floor(clock.current))
      if (clock.current >= duration) setRunning(false)
      else frame = requestAnimationFrame(advance)
    }
    frame = requestAnimationFrame(advance)
    return () => cancelAnimationFrame(frame)
  }, [running, duration, resolution])

  useEffect(() => {
    const sync = () => setPresenting(document.fullscreenElement === ref.current)
    document.addEventListener('fullscreenchange', sync)
    return () => document.removeEventListener('fullscreenchange', sync)
  }, [])

  if (!baseline || !selected) return null
  const second = Math.min(duration, Math.floor(elapsed))
  const ended = second >= duration
  const nextStop = base.stops.find((stop) => stop.time > second)
  const savings = baseline.energy_kwh[second] - selected.energy_kwh[second]
  const bothAtStop = base.samples[second].speed < 0.01 && plan.samples[second].speed < 0.01
  const seek = (time: number) => { clock.current = time; setRunning(false); setElapsed(time) }
  const toggle = () => {
    if (ended) { clock.current = 0; setElapsed(0); setRunning(true) }
    else setRunning(!running)
  }
  const fullscreen = async () => {
    try {
      if (presenting) await document.exitFullscreen()
      else await ref.current?.requestFullscreen()
    } catch {
      setPresenting(false)
    }
  }
  return (
    <section className="card c12 eco-playback" id="eco-simulation" ref={ref} aria-labelledby="eco-playback-heading">
      <div className="eco-playback-header">
        <div><h2 id="eco-playback-heading">Live route simulation</h2>
          <p className="note">Both buses follow the same stop timetable. Playback covers the first route repetition.</p></div>
        {document.fullscreenEnabled && <button className="btn sm" onClick={() => void fullscreen()}>{presenting ? 'Exit presentation' : 'Present full screen'}</button>}
      </div>
      <div className="eco-playback-status">
        <div><span>Route time</span><b>{secondsLabel(second)} / {secondsLabel(duration)}</b></div>
        <div><span>{savings < 0 ? 'Additional battery energy so far' : 'Battery energy saved so far'}</span><b>{Math.abs(savings).toFixed(3)} kWh</b></div>
        <div><span>Timetable</span><b>{ended ? 'Complete' : bothAtStop ? 'Both buses stopped' : nextStop ? `Next stop at ${secondsLabel(nextStop.time)}` : 'Final dwell'}</b></div>
      </div>
      <BusTrack label="Baseline bus" trace={baseline} active={base.samples[second]} total={base.distance}
        stopDistances={base.stops.map((stop) => stop.distance)} second={second} />
      <BusTrack label="Optimised bus" trace={selected} active={plan.samples[second]} total={plan.distance}
        stopDistances={plan.stops.map((stop) => stop.distance)} second={second} highlight />
      <div className="eco-playback-controls">
        <button className="btn primary" onClick={toggle}>{ended ? 'Replay' : running ? 'Pause' : 'Play simulation'}</button>
        <button className="btn sm" onClick={() => seek(0)}>Reset</button>
        <button className="btn sm" disabled={!nextStop} onClick={() => seek(nextStop?.time ?? duration)}>Next stop</button>
        <label>Playback speed <select value={resolution} onChange={(e) => setResolution(Number(e.target.value))}>
          {[1, 4, 8, 16].map((speed) => <option key={speed} value={speed}>{speed}×</option>)}
        </select></label>
      </div>
      <label className="eco-scrubber">
        <span>Jump to elapsed time</span>
        <input type="range" value={second} min={0} max={duration} onChange={(e) => seek(Number(e.target.value))}
          aria-valuetext={`${second} of ${duration} seconds`} />
      </label>
      <p className="note">Negative battery power shows regeneration reaching the modeled pack. The full-duty comparison includes every repetition and depot charging.</p>
    </section>
  )
}

export function EcoSearch({ study }: { study: Artifact['study'] }) {
  const [stage, setStage] = useState(0)
  const active = study.levers[stage]
  const results = study.trials.filter((item) => item.stage === active.stage)
  const search = results.find((item) => item.route_search)?.route_search
  const ordinal = ['1. Driving', '2. Regeneration', '3. Cabin cooling', '4. Depot charging']
  const before = study.baseline.depot.worst_model_annual_cost_upper_inr -
    study.levers.slice(0, stage).reduce((total, row) => total + row.annual_score_inr_saved, 0)
  return (
    <section className="card c12 eco-search">
      <h2>How the optimiser chose the plan</h2>
      <p className="note">The search keeps the stops and times fixed. Each stage compares feasible candidates using electricity plus the worst-model annual pack cost ceiling.</p>
      <div className="eco-search-steps" aria-label="Optimisation stages">
        {study.levers.map((item, i) => <button key={item.stage} className={`btn sm${stage === i ? ' primary' : ''}`}
          aria-pressed={stage === i} onClick={() => setStage(i)}>{ordinal[i] ?? item.stage}</button>)}
      </div>
      <h3>{active.stage}</h3>
      <div className="eco-search-summary">
        <div><span>Annual cost ceiling before</span><b>{rupees(before)}</b></div>
        <div><span>Annual cost ceiling after</span><b>{rupees(before - active.annual_score_inr_saved)}</b></div>
        <div><span>Electricity savings added</span><b>{rupees(active.annual_electricity_inr_saved)} / yr</b></div>
        <div><span>Route energy savings added</span><b>{active.route_kwh_saved.toFixed(2)} kWh</b></div>
      </div>
      {stage === 0 && <p className="note">At each stop the dynamic programme evaluates speed profiles with different acceleration, cruise, coast and braking points. It carries forward feasible states of charge, then checks the proposed full duty against the dynamic battery model.</p>}
      {stage === 0 && search && <p className="eco-search-counts">
        <span><b>{search.profiles_per_leg.join(' / ')}</b> profiles by leg</span>
        <span><b>{search.tested_transitions.toLocaleString('en-IN')}</b> state transitions checked</span>
        <span><b>{search.retained_labels.toLocaleString('en-IN')}</b> states retained across the duty</span>
      </p>}
      {stage === 3 && <p className="note">Charging start times are screened against arrival, charging duration and the tariff. Full battery-ageing results are shown for each charge-cap finalist.</p>}
      {results.length > 0 && <div className="tblwrap"><table className="tbl">
        <thead><tr><th>Candidate settings</th><th>Battery energy per duty</th><th>Electricity / yr</th><th>Cost ceiling / yr</th></tr></thead>
        <tbody>{results.map((trial, i) => <tr key={i}><th scope="row">
          {stage === 0 ? 'Dynamic-programme speed profile' : stage === 1 ? `${Math.round(100 * trial.settings.regeneration)}% regeneration`
            : stage === 2 ? `${trial.settings.setpoint_c} °C · ${trial.settings.precool_minutes} min pre-cool · ${Math.round(100 * trial.settings.regeneration)}% regen`
              : `${localHour(trial.charge_start_hour)} · ${trial.charge_cap_pct}% cap`}
        </th>
        {trial.issue ? <td colSpan={3}>{trial.issue}</td> : <>
          <td>{trial.route_kwh?.toFixed(2)} kWh</td>
          <td>{trial.annual_electricity_inr == null ? '—' : rupees(trial.annual_electricity_inr)}</td>
          <td>{trial.annual_score_inr == null ? '—' : rupees(trial.annual_score_inr)}</td>
        </>}</tr>)}</tbody>
      </table></div>}
    </section>
  )
}

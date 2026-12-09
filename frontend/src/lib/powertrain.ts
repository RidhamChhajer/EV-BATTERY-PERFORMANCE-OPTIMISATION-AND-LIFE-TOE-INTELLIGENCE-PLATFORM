import type { Scenario } from '../api/types'
import { hhmm } from './scenario'
import type { Overrides } from './busB'

/**
 * Illustrative powertrain model for the Powertrain Lab.
 *
 * What is real and what is not: battery life, range and cost come from the NREL-based engine (the page sends the levers below to /compare).
 * Everything in this file (motor map, regeneration chain, brake blending, firmware effects) is an ASSUMED, illustrative model. It turns a list of
 * named changes to the machine into new values for the engine's own levers (energy per km, pack heat rise, charge cap, charge start).
 * It has not been measured on a bus. Every number is a labelled assumption in BASE below.
 */

export type Subsystem = 'motor' | 'inverter' | 'regen' | 'brakes' | 'pack' | 'cooling' | 'charger' | 'controller'
export type ChangeKind = 'software' | 'firmware' | 'hardware'
export type PresetId = 'efficiency' | 'guardian' | 'co'

export type Change = { subsystem: Subsystem; parameter: string; from: string; to: string; kind: ChangeKind; effect: string }

/** ASSUMED baseline of the stock powertrain (a typical 12 m city bus, round numbers). */
export const BASE = {
  inverterEta: 0.955,      // Si IGBT inverter, average over the drive cycle
  gearEta: 0.97,           // single-speed reduction gear
  packEta: 0.965,          // battery resistance loss at the pack's usual temperature
  brakeShare: 0.30,        // share of traction energy that returns as braking energy in city stop-and-go
  regenCapture: 0.40,      // share of braking energy that ends up back in the pack (stock blending, limited at high SOC)
  regenBlend: 0.55,        // share of braking torque done by the motor instead of the friction brakes
  auxShare: 0.10,          // air conditioning, pumps and electronics, as a share of the stated energy use
  speedLimitKmh: 62,
} as const

/** Peak and width of the motor efficiency island. `tune` 0 = stock calibration, 1 = retuned torque split and field weakening. */
export function motorEta(speed: number, torque: number, tune: 0 | 1): number {
  const peak = tune ? 0.950 : 0.935
  const cs = tune ? 0.52 : 0.62, ct = tune ? 0.50 : 0.60
  const ws = tune ? 0.55 : 0.42, wt = tune ? 0.62 : 0.45
  const d = ((speed - cs) / ws) ** 2 + ((torque - ct) / wt) ** 2
  return Math.max(0.6, peak - 0.05 * d)
}

/** A repeatable cloud of motor operating points (speed and torque as fractions of rated). `shift` moves the cloud toward the efficient island, which is what the retuned gear and torque-split control does. */
export function opPoints(shift: 0 | 1, n = 90): { s: number; t: number }[] {
  const out: { s: number; t: number }[] = []
  let a = 12345
  const rnd = () => { a = (a * 1664525 + 1013904223) % 4294967296; return a / 4294967296 }
  for (let i = 0; i < n; i++) {
    const u = rnd(), v = rnd(), w = rnd()
    // stop-and-go cycle: many low-speed low-torque points, some cruise, some hard accelerations
    const s = 0.12 + 0.62 * u * (0.55 + 0.45 * w), t = 0.10 + 0.78 * v ** 1.4 * (0.5 + 0.5 * (1 - u))
    out.push(shift ? { s: Math.min(0.95, 0.10 + s * 0.82 + 0.16 * (1 - u)), t: Math.min(0.95, 0.30 + t * 0.62) } : { s, t })
  }
  return out
}
export const meanMotorEta = (shift: 0 | 1, tune: 0 | 1 = shift) => { const p = opPoints(shift); return p.reduce((x, q) => x + motorEta(q.s, q.t, tune), 0) / p.length }

export type Params = { motorMean: number; inverterEta: number; regenCapture: number; regenBlend: number; auxScale: number; speedFactor: number; packEta: number }
const STOCK: Params = { motorMean: meanMotorEta(0), inverterEta: BASE.inverterEta, regenCapture: BASE.regenCapture, regenBlend: BASE.regenBlend, auxScale: 1, speedFactor: 1, packEta: BASE.packEta }
const drive = (p: Params) => p.motorMean * p.inverterEta * BASE.gearEta

/** Energy per km at the battery for the given parameters, calibrated so the stock powertrain returns exactly `e0` (the scenario's own energy use). */
export function energyPerKm(e0: number, p: Params): number {
  const aux = BASE.auxShare * e0
  const w = (e0 - aux) / (1 / (drive(STOCK) * STOCK.packEta) - BASE.brakeShare * STOCK.regenCapture * STOCK.packEta)   // traction energy at the wheels per km
  const ws = w * p.speedFactor
  return ws / (drive(p) * p.packEta) - BASE.brakeShare * ws * p.regenCapture * p.packEta + aux * p.auxScale
}

const PARAMS: Record<PresetId, Params> = {
  efficiency: { motorMean: meanMotorEta(1), inverterEta: 0.980, regenCapture: 0.58, regenBlend: 0.80, auxScale: 1, speedFactor: 0.98, packEta: BASE.packEta },
  guardian:   { ...STOCK, regenCapture: 0.44, regenBlend: 0.60, packEta: 0.975, auxScale: 1.02 },
  co:         { motorMean: meanMotorEta(1), inverterEta: 0.980, regenCapture: 0.62, regenBlend: 0.84, auxScale: 0.93, speedFactor: 0.98, packEta: 0.975 },
}

export type PresetDef = { id: PresetId; title: string; promise: string; tag: string; blurb: string }
export const PRESETS: PresetDef[] = [
  { id: 'efficiency', title: 'Efficiency Drive', tag: 'Motor and regeneration', promise: 'Waste less energy between the pack and the road.', blurb: 'Retunes the motor control map, raises regeneration and swaps the inverter, so less energy is lost and more comes back when braking.' },
  { id: 'guardian', title: 'Pack Guardian', tag: 'Battery and cooling', promise: 'Keep the cells cooler and less full, so the pack lasts longer.', blurb: 'Better cooling, a lower charge cap, a smarter charge start and a thermal derating curve, all aimed at slowing cell ageing.' },
  { id: 'co', title: 'Co-optimised', tag: 'Whole system', promise: 'Everything above, plus software that makes the parts work together.', blurb: 'Adds coupling logic only software can do: regeneration limited by charge level and cell temperature, torque tied to coolant temperature, cabin pre-cooling on the grid.' },
]

export type Outcome = {
  id: PresetId | 'base'
  changes: Change[]
  /** The engine levers this preset changes. Sent to /compare, so life and cost are the NREL engine's numbers. */
  diff: Overrides
  kwhPerKm: number
  regenKwhDay: number
  motorEfficiency: number    // motor, inverter and gear together, over the drive cycle
  brakeWear: number          // friction brake use, stock = 100
  regenBlend: number
  /** Drawing inputs for the 3D scene, 0..1 */
  look: { motorGlow: number; regen: number; brakeHeat: number; loss: number; coolant: number; link: number; shimmer: number; capPct: number; chip: number }
}

const clamp = (x: number, a: number, b: number) => Math.max(a, Math.min(b, x))
const pct = (x: number) => `${Math.round(x * 100)} %`

/** Energy per km and the charge start that still finishes before departure (ends 30 minutes early, on a half hour). */
function chargeStart(s: Scenario, energyPerDay: number): number {
  const needH = s.charge_power_kw > 0 ? energyPerDay / (s.charge_power_kw * (s.charger_efficiency || 0.92)) : 2
  const start = s.departure_hour - needH * 1.15 - 0.5
  return (Math.floor(clamp(start, 0, 23.5) * 2) / 2 + 24) % 24
}

export function applyPreset(s: Scenario, id: PresetId | 'base'): Outcome {
  const e0 = s.kwh_per_km
  const stock = STOCK
  const p = id === 'base' ? stock : PARAMS[id]
  const eff = id === 'efficiency' || id === 'co', pack = id === 'guardian' || id === 'co'
  const kwh = energyPerKm(e0, p)
  const km = s.km_per_day
  const diff: Overrides = {}
  const changes: Change[] = []
  const add = (c: Change) => changes.push(c)

  if (eff) {
    add({ subsystem: 'motor', parameter: 'Torque-split and field-weakening map', from: 'Stock calibration', to: 'Retuned for the efficiency island', kind: 'software', effect: `Motor, inverter and gear efficiency ${pct(drive(stock))} to ${pct(drive(p))}` })
    add({ subsystem: 'inverter', parameter: 'Inverter power stage', from: 'Silicon IGBT', to: 'Silicon carbide MOSFET', kind: 'hardware', effect: 'Switching loss falls by about two thirds' })
    add({ subsystem: 'regen', parameter: 'Regeneration strength', from: pct(stock.regenCapture), to: pct(p.regenCapture), kind: 'firmware', effect: 'More braking energy goes back into the pack' })
    add({ subsystem: 'brakes', parameter: 'Brake blending', from: `${pct(stock.regenBlend)} motor`, to: `${pct(p.regenBlend)} motor`, kind: 'firmware', effect: 'Friction brakes do less, so pads wear slower' })
    add({ subsystem: 'controller', parameter: 'Eco speed limiter and coast-down point', from: `${BASE.speedLimitKmh} km/h`, to: `${Math.round(BASE.speedLimitKmh * 0.89)} km/h, coast earlier`, kind: 'software', effect: 'Less air drag and fewer hard stops' })
  }
  if (pack) {
    const cap = Math.min(s.soc_max_pct, 90)
    const heat = Math.max(0, s.heat_rise_c - (id === 'co' ? 2.5 : 2))
    if (cap < s.soc_max_pct) diff.soc_max_pct = cap
    if (heat < s.heat_rise_c) diff.heat_rise_c = Math.round(heat * 10) / 10
    add({ subsystem: 'pack', parameter: 'Charge cap', from: `${Math.round(s.soc_max_pct)} %`, to: `${Math.round(cap)} %`, kind: 'firmware', effect: 'Less time spent very full, which slows ageing' })
    add({ subsystem: 'cooling', parameter: 'Coolant setpoint and pump curve', from: 'Fixed speed pump', to: 'Temperature-following pump', kind: 'software', effect: 'Cells run cooler on hot days' })
    add({ subsystem: 'cooling', parameter: 'Cold plate', from: 'Standard plate', to: 'Higher-flow plate', kind: 'hardware', effect: `Pack warmer than air by ${s.heat_rise_c.toFixed(1)} to ${heat.toFixed(1)} °C` })
    add({ subsystem: 'charger', parameter: 'Charge start', from: hhmm(s.charge_start_hour), to: '', kind: 'software', effect: 'Pack waits full for fewer hours, and charges in the cheaper tariff window' })
    add({ subsystem: 'controller', parameter: 'Thermal derating curve', from: 'None', to: 'Torque eases above 40 °C cells', kind: 'firmware', effect: 'Protects cells on the hottest days' })
  }
  if (id === 'co') {
    add({ subsystem: 'regen', parameter: 'Regeneration limited by charge and temperature', from: 'Independent', to: 'Coupled to pack state', kind: 'software', effect: 'Regeneration stays high without pushing a full or hot pack' })
    add({ subsystem: 'motor', parameter: 'Torque ceiling linked to coolant', from: 'Fixed', to: 'Follows coolant temperature', kind: 'software', effect: 'Motor and pack share one thermal budget' })
    add({ subsystem: 'controller', parameter: 'Cabin pre-cooling while plugged in', from: 'Off', to: 'On', kind: 'software', effect: 'Air conditioning load moves from the battery to the grid' })
  }

  if (Math.abs(kwh - e0) > 1e-6) diff.kwh_per_km = Math.round(kwh * 1000) / 1000
  if (pack) {
    const start = chargeStart(s, kwh * km)
    if (Math.abs(start - s.charge_start_hour) > 1e-6) diff.charge_start_hour = start
    const c = changes.find((x) => x.parameter === 'Charge start')
    if (c) c.to = hhmm(start)
  }

  const w = (e0 - BASE.auxShare * e0) / (1 / (drive(stock) * stock.packEta) - BASE.brakeShare * stock.regenCapture * stock.packEta)
  const ws = w * p.speedFactor
  const regenKwhDay = BASE.brakeShare * ws * p.regenCapture * p.packEta * km
  const brakeWear = ((1 - p.regenBlend) / (1 - stock.regenBlend)) * 100
  const loss = clamp((1 - drive(p)) / (1 - drive(stock)), 0, 1)
  return {
    id, changes, diff, kwhPerKm: kwh, regenKwhDay, motorEfficiency: drive(p), brakeWear, regenBlend: p.regenBlend,
    look: {
      motorGlow: clamp((drive(p) - 0.8) / 0.15, 0, 1), regen: clamp((p.regenCapture - 0.3) / 0.4, 0, 1), brakeHeat: clamp(1 - p.regenBlend, 0, 1),
      loss, coolant: pack ? (id === 'co' ? 1 : 0.85) : 0.3, link: id === 'co' ? 1 : id === 'base' ? 0.15 : 0.55,
      shimmer: pack ? clamp((s.heat_rise_c - (diff.heat_rise_c ?? s.heat_rise_c)) < 0 ? 0 : (diff.heat_rise_c ?? s.heat_rise_c) / Math.max(s.heat_rise_c, 0.1), 0, 1) : 1,
      capPct: pack ? Math.min(s.soc_max_pct, 90) : s.soc_max_pct, chip: id === 'efficiency' || id === 'co' ? 1 : 0,
    },
  }
}

/** One short line for the page: what the preset did to the machine and to the engine's outputs. */
export function verdict(parts: { energyPct: number; lifeYears: number | null; rupees: number | null; lifeAtLeast?: boolean }): string {
  const out: string[] = []
  if (Math.abs(parts.energyPct) >= 0.5) out.push(`${parts.energyPct < 0 ? '−' : '+'}${Math.abs(parts.energyPct).toFixed(0)} % energy per km`)
  if (parts.lifeYears != null && Math.abs(parts.lifeYears) >= 0.05) out.push(`${parts.lifeAtLeast ? 'at least ' : ''}${parts.lifeYears > 0 ? '+' : '−'}${Math.abs(parts.lifeYears).toFixed(1)} years of battery life`)
  if (parts.rupees != null && Math.abs(parts.rupees) >= 0.005) out.push(`₹${Math.abs(parts.rupees).toFixed(2)} ${parts.rupees < 0 ? 'less' : 'more'} per km`)
  return out.join(', ')
}

/** Values the efficiency map draws, so the picture and the model use the same function. */
export const MAP_STEPS = 24

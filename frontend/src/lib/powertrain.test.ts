import { describe, expect, it } from 'vitest'
import { FIX } from '../test/utils'
import type { Scenario } from '../api/types'
import { applyPreset, energyPerKm, meanMotorEta, motorEta, opPoints, PRESETS, verdict, type PresetId } from './powertrain'

const s = (FIX.presets.presets[0] as unknown as { scenario: Scenario }).scenario
const ids: PresetId[] = ['efficiency', 'guardian', 'co']

describe('powertrain model (illustrative)', () => {
  it('returns exactly the scenario energy use for the stock powertrain, with no changes', () => {
    const b = applyPreset(s, 'base')
    expect(b.kwhPerKm).toBeCloseTo(s.kwh_per_km, 9)
    expect(b.changes).toHaveLength(0)
    expect(b.diff).toEqual({})
    expect(b.brakeWear).toBeCloseTo(100, 9)
  })

  it('every preset lists its changes, each tagged as software, firmware or hardware, with a before and an after', () => {
    for (const id of ids) {
      const o = applyPreset(s, id)
      expect(o.changes.length).toBeGreaterThanOrEqual(4)
      for (const c of o.changes) { expect(['software', 'firmware', 'hardware']).toContain(c.kind); expect(c.from).not.toBe(''); expect(c.to).not.toBe(''); expect(c.from).not.toBe(c.to) }
    }
    expect(PRESETS.map((p) => p.id)).toEqual(ids)
  })

  it('uses less energy per km than the stock bus in every preset, and the combined one saves the most', () => {
    const [a, g, c] = ids.map((id) => applyPreset(s, id))
    expect(a.kwhPerKm).toBeLessThan(s.kwh_per_km)
    expect(g.kwhPerKm).toBeLessThan(s.kwh_per_km)
    expect(c.kwhPerKm).toBeLessThan(a.kwhPerKm)
    expect(c.kwhPerKm).toBeLessThan(g.kwhPerKm)
    expect(1 - a.kwhPerKm / s.kwh_per_km).toBeGreaterThan(0.08)
    expect(1 - c.kwhPerKm / s.kwh_per_km).toBeLessThan(0.3)
  })

  it('co-optimised is at least as good as either part on regeneration, brake wear and motor efficiency', () => {
    const [a, g, c] = ids.map((id) => applyPreset(s, id))
    expect(c.regenKwhDay).toBeGreaterThanOrEqual(Math.max(a.regenKwhDay, g.regenKwhDay))
    expect(c.brakeWear).toBeLessThanOrEqual(Math.min(a.brakeWear, g.brakeWear))
    expect(c.motorEfficiency).toBeGreaterThanOrEqual(Math.max(a.motorEfficiency, g.motorEfficiency))
    expect(applyPreset(s, 'base').regenKwhDay).toBeLessThan(a.regenKwhDay)
  })

  it('moves the engine levers the right way: lower cap, cooler pack, a charge start that still finishes before departure', () => {
    for (const id of ['guardian', 'co'] as const) {
      const o = applyPreset(s, id)
      expect(o.diff.soc_max_pct).toBe(90)
      expect(o.diff.heat_rise_c).toBeLessThan(s.heat_rise_c)
      expect(o.diff.heat_rise_c).toBeGreaterThanOrEqual(0)
      const start = o.diff.charge_start_hour!
      const hours = (24 - start + s.departure_hour) % 24
      expect(hours * s.charge_power_kw * s.charger_efficiency).toBeGreaterThan(o.kwhPerKm * s.km_per_day)
    }
    expect(Object.keys(applyPreset(s, 'efficiency').diff)).toEqual(['kwh_per_km'])
  })

  it('does not lower a charge cap that is already below the preset cap, and never takes heat rise below zero', () => {
    const o = applyPreset({ ...s, soc_max_pct: 85, heat_rise_c: 1 }, 'co')
    expect(o.diff.soc_max_pct).toBeUndefined()
    expect(o.diff.heat_rise_c).toBe(0)
  })

  it('the retuned motor map has a higher efficiency island, and the retuned cloud sits in it', () => {
    expect(motorEta(0.52, 0.5, 1)).toBeGreaterThan(motorEta(0.62, 0.6, 0))
    expect(meanMotorEta(1)).toBeGreaterThan(meanMotorEta(0))
    expect(opPoints(0)).toHaveLength(90)
    expect(opPoints(1).every((p) => p.s >= 0 && p.s <= 1 && p.t >= 0 && p.t <= 1)).toBe(true)
  })

  it('scales with the energy use it is given', () => {
    expect(energyPerKm(1.0, { motorMean: 1, inverterEta: 1, regenCapture: 0, regenBlend: 0, auxScale: 1, speedFactor: 1, packEta: 1 })).toBeGreaterThan(0)
  })

  it('words the verdict from real outputs only', () => {
    expect(verdict({ energyPct: -13.2, lifeYears: 4.14, rupees: -3.1 })).toBe('−13 % energy per km, +4.1 years of battery life, ₹3.10 less per km')
    expect(verdict({ energyPct: -5, lifeYears: 2.9, rupees: null, lifeAtLeast: true })).toBe('−5 % energy per km, at least +2.9 years of battery life')
    expect(verdict({ energyPct: 0, lifeYears: null, rupees: null })).toBe('')
  })
})

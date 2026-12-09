import * as THREE from 'three'
import type { Outcome, Subsystem } from '../lib/powertrain'
import { ANCHORS } from '../lib/labCam'
import type { BusRig } from './bus'

export type Look = Outcome['look']
const clamp = (x: number, a = 0, b = 1) => Math.max(a, Math.min(b, x))
const lerp = (a: number, b: number, t: number) => a + (b - a) * t
const VOLT = new THREE.Color(0xfacc15), REGEN = new THREE.Color(0x34d399), COOL = new THREE.Color(0x38bdf8), WARN = new THREE.Color(0xfb923c), LOSS = new THREE.Color(0xef4444), IDLE = new THREE.Color(0x27272a)

/** One 20 second stop-and-go loop: accelerate, cruise, brake, stand. Both buses run the same loop so the only difference on screen is the change. */
export const CYCLE_S = 20
export function driveCycle(t: number): { speed: number; braking: number; power: number } {
  const u = ((t % CYCLE_S) + CYCLE_S) % CYCLE_S
  const sm = (a: number, b: number, x: number) => { const k = clamp((x - a) / (b - a)); return k * k * (3 - 2 * k) }
  const speed = u < 6 ? sm(0, 6, u) : u < 12 ? 1 - 0.1 * Math.sin(((u - 6) / 6) * Math.PI) : u < 16 ? 1 - sm(12, 16, u) : 0
  const braking = u >= 12 && u < 16 ? Math.sin(((u - 12) / 4) * Math.PI) : 0
  const power = u < 6 ? 0.55 + 0.45 * Math.sin((u / 6) * Math.PI) : u < 12 ? 0.35 : 0
  return { speed, braking, power }
}

/** Which look value each subsystem owns. A subsystem that has not been changed yet shows the stock value. */
const OWNER: Record<keyof Look, Subsystem> = { motorGlow: 'motor', loss: 'inverter', chip: 'inverter', regen: 'regen', brakeHeat: 'brakes', coolant: 'cooling', shimmer: 'cooling', link: 'controller', capPct: 'pack' }
export type Applied = Partial<Record<Subsystem, number>>
export const blendLook = (base: Look, target: Look, applied: Applied): Look => {
  const o = { ...base } as Record<keyof Look, number>
  for (const k of Object.keys(base) as (keyof Look)[]) o[k] = lerp(base[k], target[k], clamp(applied[OWNER[k]] ?? 0))
  return o as Look
}

export function buildDrivetrain(rig: BusRig) {
  const k = rig.k
  const group = new THREE.Group(); group.name = 'drivetrain'
  const V = (x: number, y: number, z: number) => new THREE.Vector3(x * k, y, z)
  const solid = (c: number, e = 0, ei = 0.6) => new THREE.MeshStandardMaterial({ color: c, roughness: 0.45, metalness: 0.6, emissive: e, emissiveIntensity: e ? ei : 0 })
  const basic = (c: number | THREE.Color, o = 1) => new THREE.MeshBasicMaterial({ color: c, transparent: o < 1, opacity: o, toneMapped: false, depthWrite: o >= 1 })

  // anchors the camera, labels and focus ring use
  const anchor = Object.fromEntries((Object.keys(ANCHORS) as Subsystem[]).map((s) => [s, V(...ANCHORS[s])])) as Record<Subsystem, THREE.Vector3>

  // motor: casing, stator ring, spinning rotor with magnets, efficiency halo
  const motor = new THREE.Group(); motor.position.copy(anchor.motor)
  const casingM = solid(0x2f2f35, 0xfacc15, 0)
  const casing = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.34, 0.95, 32), casingM); casing.rotation.x = Math.PI / 2; motor.add(casing)
  ;[-0.48, 0.48].forEach((z) => { const c = new THREE.Mesh(new THREE.TorusGeometry(0.34, 0.03, 8, 32), solid(0x71717a)); c.position.z = z; motor.add(c) })
  const rotor = new THREE.Group()
  const magM = solid(0xfacc15, 0xfacc15, 0.9)
  for (let i = 0; i < 8; i++) { const m = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.07, 1.0), magM); const a = (i / 8) * Math.PI * 2; m.position.set(Math.cos(a) * 0.2, Math.sin(a) * 0.2, 0); m.rotation.z = a; rotor.add(m) }
  const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.1, 1.1, 16), solid(0x71717a)); shaft.rotation.x = Math.PI / 2; rotor.add(shaft)
  motor.add(rotor)
  const haloM = basic(VOLT, 0.7)
  const halo = [-0.55, 0.55].map((z) => { const h = new THREE.Mesh(new THREE.TorusGeometry(0.46, 0.018, 8, 48), haloM); h.position.z = z; motor.add(h); return h })
  group.add(motor)

  // inverter with chip array (silicon is dull red-brown, silicon carbide is bright)
  const inv = new THREE.Group(); inv.position.copy(anchor.inverter)
  inv.add(new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.28, 0.7), solid(0x1f1f24)))
  const chipM = new THREE.MeshBasicMaterial({ color: 0x7f1d1d, toneMapped: false }), chips: THREE.Mesh[] = []
  for (let i = 0; i < 6; i++) { const c = new THREE.Mesh(new THREE.BoxGeometry(0.2, 0.04, 0.2), chipM); c.position.set(-0.28 + (i % 3) * 0.28, 0.16, i < 3 ? -0.17 : 0.17); inv.add(c); chips.push(c) }
  group.add(inv)
  const diff = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.16, 0.5, 16), solid(0x52525b)); diff.position.set(2.2 * k, 0.5, 0); diff.rotation.x = Math.PI / 2; group.add(diff)

  // brake discs and calipers on all four wheels
  const discs: THREE.Mesh[] = [], discM: THREE.MeshBasicMaterial[] = []
  ;[-3.7 * k, 2.2 * k].forEach((x) => [-1, 1].forEach((s) => {
    const m = basic(IDLE.clone()); discM.push(m)
    const d = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.34, 0.05, 28), m); d.rotation.x = Math.PI / 2; d.position.set(x, 0.52, s * 0.98); group.add(d); discs.push(d)
    const c = new THREE.Mesh(new THREE.BoxGeometry(0.16, 0.2, 0.12), solid(0x52525b)); c.position.set(x + 0.28, 0.6, s * 0.98); group.add(c)
  }))

  // high-voltage cables: pack to inverter (index 0 is the nearest pack, so the particle at u moves pack to inverter)
  const cables = [
    new THREE.CatmullRomCurve3([V(1.5, 0.62, 0), V(1.9, 0.75, 0.3), anchor.inverter.clone().add(new THREE.Vector3(-0.3, -0.1, 0.15))]),
    new THREE.CatmullRomCurve3([V(5.1, 1.4, 0), V(3.8, 1.25, 0.35), V(2.9, 1.1, 0.2), anchor.inverter.clone().add(new THREE.Vector3(0.3, -0.05, 0.1))]),
    new THREE.CatmullRomCurve3([V(-1.5, 0.62, 0), V(0, 0.42, 0.5), V(1.4, 0.5, 0.45), V(2.0, 0.85, 0.3)]),
  ]
  const cableM = basic(0x5b4a0c, 0.9)
  cables.forEach((c) => { const t = new THREE.Mesh(new THREE.TubeGeometry(c, 36, 0.032, 6), cableM); group.add(t) })

  // coolant loop: out to the radiator at the back, and back again
  const radiator = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.9, 1.4), solid(0x16324d, 0x38bdf8, 0.1)); radiator.position.copy(anchor.cooling); group.add(radiator)
  for (let i = 0; i < 7; i++) { const f = new THREE.Mesh(new THREE.BoxGeometry(0.12, 0.02, 1.35), basic(0x38bdf8, 0.5)); f.position.set(anchor.cooling.x + 0.02, 1.52 + i * 0.13, 0); group.add(f) }
  const pipes = [
    new THREE.CatmullRomCurve3([V(1.5, 0.45, 0.85), V(3.4, 0.5, 0.95), V(5.3, 0.9, 0.7), V(5.9, 1.55, 0.5)]),
    new THREE.CatmullRomCurve3([V(5.9, 2.25, -0.5), V(5.3, 1.2, -0.8), V(3.4, 0.5, -0.9), V(1.5, 0.45, -0.85)]),
  ]
  pipes.forEach((c) => group.add(new THREE.Mesh(new THREE.TubeGeometry(c, 30, 0.03, 6), basic(0x1d4f73, 0.85))))
  const pump = new THREE.Group(); pump.position.set(0.6 * k, 0.45, 0.9)
  pump.add(new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.16, 0.16, 20), solid(0x27272a)))
  const imp = new THREE.Mesh(new THREE.BoxGeometry(0.22, 0.04, 0.04), basic(COOL)); imp.position.y = 0.1; pump.add(imp); group.add(pump)

  // controller node and its data links
  const node = new THREE.Group(); node.position.copy(anchor.controller)
  const nodeMat = new THREE.MeshBasicMaterial({ color: 0xfacc15, wireframe: true, transparent: true, opacity: 0.85, toneMapped: false })
  node.add(new THREE.Mesh(new THREE.IcosahedronGeometry(0.42, 1), nodeMat))
  const core = new THREE.Mesh(new THREE.SphereGeometry(0.2, 16, 12), basic(VOLT)); node.add(core)
  const flashRing = new THREE.Mesh(new THREE.TorusGeometry(0.7, 0.02, 8, 64), basic(0xffffff, 0)); flashRing.rotation.x = Math.PI / 2; node.add(flashRing)
  group.add(node)
  const linkTargets: Subsystem[] = ['motor', 'inverter', 'brakes', 'pack', 'cooling', 'charger']
  const links = linkTargets.map((s) => {
    const a = anchor.controller, b = anchor[s], mid = a.clone().lerp(b, 0.5); mid.y += 0.9
    const curve = new THREE.QuadraticBezierCurve3(a, mid, b)
    const m = new THREE.LineBasicMaterial({ color: 0xfacc15, transparent: true, opacity: 0.2, toneMapped: false })
    group.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(curve.getPoints(32)), m))
    return { s, curve, m }
  })

  // particles
  const particles = (n: number, size: number) => {
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3)); g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(n * 3), 3))
    const m = new THREE.PointsMaterial({ size, vertexColors: true, transparent: true, opacity: 0.95, depthWrite: false, toneMapped: false })
    const p = new THREE.Points(g, m); p.frustumCulled = false; group.add(p)
    return { g, m, n, pos: g.attributes.position.array as Float32Array, col: g.attributes.color.array as Float32Array }
  }
  const NC = 22, hv = particles(NC * cables.length, 0.15)
  const NP = 14, cool = particles(NP * pipes.length, 0.13)
  const NL = 5, data = particles(NL * links.length, 0.11)
  const NW = 36, wisp = particles(NW, 0.12)
  const wseed = Float32Array.from({ length: NW * 3 }, (_, i) => Math.abs(Math.sin(i * 12.9898) * 43758.5453) % 1)

  // ring that marks the part being changed
  const focus = new THREE.Mesh(new THREE.TorusGeometry(0.6, 0.025, 8, 48), basic(0xffffff, 0)); focus.visible = false; group.add(focus)

  group.traverse((o) => { o.raycast = () => {} })
  rig.group.add(group)
  return { group, k, anchor, motor, rotor, casingM, haloM, halo, chips, chipM, discM, hv, cables, NC, cool, pipes, NP, pump, imp, radiator, node, core, nodeMat, flashRing, links, NL, data, NW, wisp, wseed, focus, cur: { ...BASE_LOOK }, phase: 0, coolPhase: 0, spin: 0, flash: 0 }
}
export type Drivetrain = ReturnType<typeof buildDrivetrain>
const BASE_LOOK: Look = { motorGlow: 0, regen: 0, brakeHeat: 1, loss: 1, coolant: 0.3, link: 0.15, shimmer: 1, capPct: 100, chip: 0 }

export type DriveFrame = { t: number; dt: number; look: Look; focus: Subsystem | null; flash: number; reduced?: boolean }

/** Moves everything one frame. `look` is where the machine should be; each value eases toward it, so a change is seen happening, not just arriving. */
export function updateDrivetrain(d: Drivetrain, f: DriveFrame) {
  const ease = f.reduced ? 1 : 1 - Math.exp(-f.dt * 3.2), c = d.cur as Record<keyof Look, number>
  for (const key of Object.keys(f.look) as (keyof Look)[]) c[key] = lerp(c[key], f.look[key], ease)
  const t = f.reduced ? 0 : f.t, cy = driveCycle(f.reduced ? 5 : t)
  const drivingDir = cy.braking > 0.05 ? -1 : 1
  const act = clamp(cy.power + cy.braking * (0.4 + 0.6 * c.regen))
  d.phase += f.dt * (0.15 + 0.45 * act) * drivingDir
  d.coolPhase += f.dt * (0.1 + 0.5 * c.coolant)
  d.spin += f.dt * cy.speed * 14

  // motor: rotor spins with the loop, glow and halo show how efficiently it runs
  d.rotor.rotation.z = d.spin
  d.casingM.emissiveIntensity = 0.05 + 0.5 * c.motorGlow * (0.4 + 0.6 * cy.speed)
  d.haloM.opacity = 0.12 + 0.75 * c.motorGlow; d.halo.forEach((h) => h.scale.setScalar(1 + 0.04 * Math.sin(t * 4) * c.motorGlow))
  // SiC chips
  d.chipM.color.setRGB(lerp(0.5, 0.98, c.chip), lerp(0.11, 0.8, c.chip), lerp(0.11, 0.08, c.chip))
  d.chips.forEach((ch, i) => { ch.scale.y = 1 + 0.5 * c.chip * (0.5 + 0.5 * Math.sin(t * 6 + i)) })
  // brakes: friction glow = how much braking the discs still do
  const heat = c.brakeHeat * cy.braking
  d.discM.forEach((m) => m.color.copy(IDLE).lerp(WARN, clamp(heat * 1.6)))
  // cables: yellow when the pack feeds the motor, green coming back when braking
  const wantCol = drivingDir > 0 ? VOLT : REGEN
  const show = drivingDir > 0 ? 1 : clamp(0.25 + 0.75 * c.regen)
  for (let ci = 0; ci < d.cables.length; ci++) for (let i = 0; i < d.NC; i++) {
    const n = ci * d.NC + i, u = ((d.phase + i / d.NC) % 1 + 1) % 1, on = i / d.NC < show && act > 0.04
    const p = d.cables[ci].getPoint(u)
    d.hv.pos[n * 3] = on ? p.x : 0; d.hv.pos[n * 3 + 1] = on ? p.y : -50; d.hv.pos[n * 3 + 2] = on ? p.z : 0
    d.hv.col[n * 3] = wantCol.r; d.hv.col[n * 3 + 1] = wantCol.g; d.hv.col[n * 3 + 2] = wantCol.b
  }
  d.hv.g.attributes.position.needsUpdate = true; d.hv.g.attributes.color.needsUpdate = true
  // coolant
  for (let pi = 0; pi < d.pipes.length; pi++) for (let i = 0; i < d.NP; i++) {
    const n = pi * d.NP + i, p = d.pipes[pi].getPoint(((d.coolPhase + i / d.NP) % 1 + 1) % 1)
    d.cool.pos[n * 3] = p.x; d.cool.pos[n * 3 + 1] = p.y; d.cool.pos[n * 3 + 2] = p.z
    d.cool.col[n * 3] = COOL.r; d.cool.col[n * 3 + 1] = COOL.g; d.cool.col[n * 3 + 2] = COOL.b
  }
  d.cool.g.attributes.position.needsUpdate = true; d.cool.g.attributes.color.needsUpdate = true
  d.pump.rotation.y = d.coolPhase * 18
  ;(d.radiator.material as THREE.MeshStandardMaterial).emissiveIntensity = 0.05 + 0.5 * c.coolant
  // controller and data links
  d.node.rotation.y = t * 0.5; d.core.scale.setScalar(1 + 0.15 * Math.sin(t * 3) * (0.3 + c.link))
  d.nodeMat.opacity = 0.45 + 0.5 * c.link
  d.flash = f.reduced ? 0 : Math.max(f.flash, d.flash - f.dt * 1.4)
  const fr = d.flashRing.material as THREE.MeshBasicMaterial
  fr.opacity = d.flash * 0.9; d.flashRing.scale.setScalar(1 + (1 - d.flash) * 1.6); d.flashRing.visible = d.flash > 0.02
  d.links.forEach((l, li) => {
    const hot = f.focus === l.s || (f.focus === 'regen' && l.s === 'inverter')
    l.m.opacity = hot ? 1 : 0.12 + 0.55 * c.link; l.m.color.set(hot ? 0xffffff : 0xfacc15)
    for (let i = 0; i < d.NL; i++) {
      const n = li * d.NL + i, p = l.curve.getPoint(((t * (0.15 + 0.5 * c.link) + i / d.NL + li * 0.13) % 1 + 1) % 1)
      d.data.pos[n * 3] = p.x; d.data.pos[n * 3 + 1] = p.y; d.data.pos[n * 3 + 2] = p.z
      const w = hot ? 1 : 0.6 + 0.4 * c.link
      d.data.col[n * 3] = w; d.data.col[n * 3 + 1] = hot ? 1 : 0.85 * w; d.data.col[n * 3 + 2] = hot ? 1 : 0.15
    }
  })
  d.data.g.attributes.position.needsUpdate = true; d.data.g.attributes.color.needsUpdate = true
  // loss wisps: red motes that rise from the motor and inverter, thinner the more efficient it runs
  const vis = Math.round(d.NW * clamp(c.loss * (0.35 + 0.65 * act)))
  for (let i = 0; i < d.NW; i++) {
    const u = (t * (0.3 + 0.2 * d.wseed[i * 3]) + d.wseed[i * 3 + 1]) % 1, on = i < vis
    d.wisp.pos[i * 3] = on ? d.anchor.motor.x + (d.wseed[i * 3 + 2] - 0.5) * 1.0 : 0
    d.wisp.pos[i * 3 + 1] = on ? 0.9 + u * 1.1 : -50
    d.wisp.pos[i * 3 + 2] = on ? (d.wseed[i * 3 + 1] - 0.5) * 0.8 : 0
    d.wisp.col[i * 3] = LOSS.r * (1 - u * 0.6); d.wisp.col[i * 3 + 1] = LOSS.g; d.wisp.col[i * 3 + 2] = LOSS.b
  }
  d.wisp.g.attributes.position.needsUpdate = true; d.wisp.g.attributes.color.needsUpdate = true
  // ring on the part being changed
  const fm = d.focus.material as THREE.MeshBasicMaterial
  d.focus.visible = !!f.focus
  if (f.focus) { d.focus.position.copy(d.anchor[f.focus]); d.focus.scale.setScalar(1 + 0.12 * Math.sin(t * 8)); d.focus.rotation.x = t; fm.opacity = 0.8; (fm.color as THREE.Color).set(0xffffff) }
  return { cycle: cy, cur: c as Look }
}

export function disposeDrivetrain(d: Drivetrain) {
  d.group.traverse((o) => {
    const m = o as THREE.Mesh
    m.geometry?.dispose?.()
    const mat = m.material as THREE.Material | THREE.Material[] | undefined
    ;(Array.isArray(mat) ? mat : mat ? [mat] : []).forEach((x) => x.dispose())
  })
}

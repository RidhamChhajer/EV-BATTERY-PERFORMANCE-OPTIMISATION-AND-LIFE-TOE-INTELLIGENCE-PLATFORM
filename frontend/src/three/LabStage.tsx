import { Suspense, useEffect, useMemo, useRef, useState, type ElementRef } from 'react'
import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { Html, OrbitControls, PerformanceMonitor } from '@react-three/drei'
import { Bloom, EffectComposer, Vignette } from '@react-three/postprocessing'
import * as THREE from 'three'
import { buildBus, disposeRig, easePaint, paintHealth, setShellOpacity, updateMods } from './bus'
import { Floor, StageBoundary } from './BusStage'
import { updateShimmer } from './instruments'
import { buildDrivetrain, driveCycle, updateDrivetrain, type Look } from './drivetrain'
import { ANCHORS, OVERVIEW, type LabCam } from '../lib/labCam'
import { hasWebGL } from './webgl'
import { tempRGB } from '../lib/colors'
import type { Subsystem } from '../lib/powertrain'

const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion:reduce)').matches

/** One of the two buses. `look` is where its machine should be right now; the scene eases toward it. */
export type LabBusSpec = {
  key: 'a' | 'b'; label: string; offsetZ: number; look: Look
  heatRiseC: number; focus: Subsystem | null; flashKey: number; caption: { sub: Subsystem; text: string } | null; parts: boolean
}
const PART_LABEL: Partial<Record<Subsystem, string>> = { motor: 'Motor', inverter: 'Inverter', brakes: 'Brakes', pack: 'Battery', cooling: 'Cooling', controller: 'Software: BMS + drive controller' }

function LabBus({ spec, shell, labels }: { spec: LabBusSpec; shell: number; labels: boolean }) {
  const rig = useMemo(() => { const r = buildBus(12); r.depot.group.visible = false; r.lane.group.visible = true; return r }, [])
  const dt = useMemo(() => buildDrivetrain(rig), [rig])
  useEffect(() => () => disposeRig(rig), [rig])
  useEffect(() => { setShellOpacity(rig, shell) }, [rig, shell])
  const target = useMemo(() => new THREE.Color(), [])
  const flash = useRef(0), lastFlash = useRef(spec.flashKey), road = useRef(0), spin = useRef(0)
  useEffect(() => { const U = rig.U; U.mode.value = 1; U.glow.value = 1.3; U.socMin.value = 0.1; U.wear.value = 0; paintHealth(rig, 100, 80, tempRGB(25 + 3.5 * spec.heatRiseC)) }, [rig]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (lastFlash.current !== spec.flashKey && !reducedMotion()) flash.current = 1; lastFlash.current = spec.flashKey }, [spec.flashKey])
  const capEase = useRef<number | null>(null)

  useFrame(({ clock }, delta) => {
    const rm = reducedMotion(), t = rm ? 0 : clock.elapsedTime, dtt = Math.min(delta, 0.1)
    const out = updateDrivetrain(dt, { t, dt: dtt, look: spec.look, focus: spec.focus, flash: flash.current, reduced: rm })
    flash.current = Math.max(0, flash.current - dtt * 1.4)
    const cur = out.cur, cyc = out.cycle
    // pack: the ring tick is the charge cap, the arc follows the state of charge through the loop, the colour is cell temperature
    capEase.current = capEase.current == null || rm ? cur.capPct : capEase.current + (cur.capPct - capEase.current) * (1 - Math.exp(-dtt * 3))
    const capF = capEase.current / 100
    const soc = capF - 0.32 * (0.5 - 0.5 * Math.cos(((t % 20) / 20) * Math.PI * 2)) + 0.03 * cyc.braking * cur.regen
    rig.U.socMax.value = capF; rig.U.soc.value = Math.min(capF, Math.max(0.12, soc)); rig.U.time.value = t
    // cell temperature follows the shimmer look value: hotter stock pack, cooler optimised pack
    const tempC = 25 + 3.5 * spec.heatRiseC * (0.25 + 0.75 * cur.shimmer)
    const rgb = tempRGB(tempC); target.setRGB(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255)
    easePaint(rig, target, rm ? 1 : 1 - Math.exp(-dtt * 4))
    updateMods(rig, { explode: 0, selected: null, hovered: null, isolate: false, scanX: null, scanOffsetX: 0, pulse: flash.current * flash.current * (spec.focus === 'pack' ? 1 : 0.2), thick: 1, dim: 1 })
    updateShimmer(rig.shimmer, { t, strength: 0.85 * cur.shimmer, visible: true })
    spin.current += dtt * cyc.speed * 6; road.current += dtt * cyc.speed * 5
    rig.wheels.forEach((w) => { w.rotation.z = -spin.current })
    rig.lane.group.position.x = road.current % rig.lane.step
  })

  const cap = spec.caption
  const [cx, cy, cz] = cap ? ANCHORS[cap.sub] : [0, 0, 0]
  return (
    <group position={[0, 0, spec.offsetZ]}>
      <primitive object={rig.group} />
      <Html position={[-3.6, 3.95, 0]} center className="lbl3d bus" zIndexRange={[5, 0]}>{spec.label}</Html>
      {labels && spec.parts && (Object.keys(PART_LABEL) as Subsystem[]).map((s) => {
        const [x, y, z] = ANCHORS[s]
        return <Html key={s} position={[x, y + (s === 'controller' ? 0.85 : s === 'motor' ? -0.3 : 0.55), s === 'motor' ? z + 0.7 : z]} center className={`lbl3d lab-part${spec.focus === s ? ' on' : ''}`} zIndexRange={[4, 0]}>{PART_LABEL[s]}</Html>
      })}
      {cap && <Html position={[cx, cy + 1.25, cz + 0.4]} center className="lbl3d lab-cap" zIndexRange={[8, 0]}>{cap.text}</Html>}
    </group>
  )
}

function LabCamera({ cam, insetLeft }: { cam: LabCam; insetLeft: number }) {
  const controls = useRef<ElementRef<typeof OrbitControls>>(null)
  const camera = useThree((s) => s.camera), size = useThree((s) => s.size)
  const aspect = size.width / Math.max(1, size.height)
  const shift = useRef(insetLeft / 2)
  const goal = useRef<{ pos: THREE.Vector3; target: THREE.Vector3 } | null>(null)
  useEffect(() => {
    const target = new THREE.Vector3(...cam.target), k = Math.min(1.8, Math.max(1, 1.5 / aspect))
    goal.current = { pos: new THREE.Vector3(...cam.pos).sub(target).multiplyScalar(k).add(target), target }
    if (reducedMotion() && controls.current) { camera.position.copy(goal.current.pos); controls.current.target.copy(goal.current.target); controls.current.update(); goal.current = null }
  }, [cam, camera, aspect])
  useFrame((_, dt) => {
    const want = insetLeft / 2, pc = camera as THREE.PerspectiveCamera
    shift.current = reducedMotion() ? want : shift.current + (want - shift.current) * (1 - Math.exp(-dt * 7))
    if (Math.abs(shift.current - want) < 0.4) shift.current = want
    if (shift.current === 0) { if (pc.view?.enabled) pc.clearViewOffset() } else pc.setViewOffset(size.width, size.height, -shift.current, 0, size.width, size.height)
    const g = goal.current, ct = controls.current
    if (!g || !ct) return
    const k = 1 - Math.exp(-dt * 3.2)
    camera.position.lerp(g.pos, k); ct.target.lerp(g.target, k); ct.update()
    if (camera.position.distanceTo(g.pos) < 0.04) goal.current = null
  })
  return <OrbitControls ref={controls} makeDefault enableDamping dampingFactor={0.08} minDistance={3} maxDistance={50} maxPolarAngle={Math.PI * 0.52} onStart={() => { goal.current = null }} />
}

type Props = { buses: LabBusSpec[]; cam: LabCam; insetLeft: number; xray: boolean; labels: boolean; ariaLabel: string }

function Stage({ buses, cam, insetLeft, xray, labels, ariaLabel }: Props) {
  const [lowPower, setLowPower] = useState(false)
  const post = !lowPower
  return (
    <Canvas flat dpr={lowPower ? 1 : [1, 1.5]} camera={{ position: OVERVIEW.pos, fov: 36, near: 0.1, far: 120 }} gl={{ antialias: !post, alpha: false, powerPreference: 'high-performance' }} role="img" aria-label={ariaLabel}>
      <color attach="background" args={['#09090b']} />
      <PerformanceMonitor onDecline={() => setLowPower(true)} />
      <ambientLight intensity={0.62} />
      <hemisphereLight args={['#c9d4ff', '#1a1305', 0.35]} />
      <directionalLight position={[6, 10, 8]} intensity={1.5} />
      <pointLight position={[-8, 4, -6]} intensity={30} color="#FACC15" distance={30} />
      <Floor />
      {buses.map((b) => <LabBus key={b.key} spec={b} shell={xray ? 0.22 : 0.6} labels={labels} />)}
      <LabCamera cam={cam} insetLeft={insetLeft} />
      {post && (
        <EffectComposer multisampling={2}>
          <Bloom intensity={0.8} luminanceThreshold={0.85} luminanceSmoothing={0.25} mipmapBlur radius={0.7} />
          <Vignette eskil={false} offset={0.25} darkness={0.55} />
        </EffectComposer>
      )}
    </Canvas>
  )
}

/** The plain card shown when WebGL is missing: the same facts, no drawing. */
function Fallback({ buses }: { buses: LabBusSpec[] }) {
  return (
    <div className="v-fallback glass" role="status">
      <b>3D view is not available here</b>
      <p>Your browser could not start WebGL, so the drawing of the powertrain is switched off. Every number and every change is still listed in the panels.</p>
      {buses.map((b) => <div className="row" key={b.key}><span>{b.label}</span></div>)}
    </div>
  )
}

export function LabViewer(props: Props) {
  if (!hasWebGL()) return <Fallback buses={props.buses} />
  return (
    <StageBoundary fallback={<Fallback buses={props.buses} />}>
      <Suspense fallback={<div className="skel full" role="status" aria-busy="true" aria-label="Loading 3D view" />}><Stage {...props} /></Suspense>
    </StageBoundary>
  )
}
export { driveCycle }

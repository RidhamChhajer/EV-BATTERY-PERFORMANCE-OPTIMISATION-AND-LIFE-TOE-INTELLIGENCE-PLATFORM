import { useMemo } from 'react'
import { MAP_STEPS, meanMotorEta, motorEta, opPoints } from '../lib/powertrain'

const W = 280, H = 210, PAD = 30
const shade = (e: number) => {
  // 0.82 (dark) to 0.95 (volt): the bright island is where the motor wastes least
  const k = Math.max(0, Math.min(1, (e - 0.82) / 0.13))
  return `rgba(250,204,21,${(0.05 + 0.8 * k * k).toFixed(3)})`
}

/** Motor efficiency map: speed across, torque up. Each square is how efficient the motor is there. Dots are where the drive cycle actually operates it. */
export function EfficiencyMap({ optimised }: { optimised: boolean }) {
  const tune = optimised ? 1 : 0
  const cells = useMemo(() => {
    const out: { x: number; y: number; fill: string }[] = []
    const cw = (W - PAD) / MAP_STEPS, ch = (H - PAD) / MAP_STEPS
    for (let i = 0; i < MAP_STEPS; i++) for (let j = 0; j < MAP_STEPS; j++) out.push({ x: PAD + i * cw, y: (H - PAD) - (j + 1) * ch, fill: shade(motorEta((i + 0.5) / MAP_STEPS, (j + 0.5) / MAP_STEPS, tune)) })
    return out
  }, [tune])
  const stock = useMemo(() => opPoints(0), []), tuned = useMemo(() => opPoints(1), [])
  const px = (s: number) => PAD + s * (W - PAD), py = (t: number) => H - PAD - t * (H - PAD)
  const mean = meanMotorEta(optimised ? 1 : 0, tune)
  return (
    <figure className="effmap">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Motor efficiency map. Average efficiency over the drive cycle ${(mean * 100).toFixed(1)} percent`}>
        {cells.map((c, i) => <rect key={i} x={c.x} y={c.y} width={(W - PAD) / MAP_STEPS + 0.4} height={(H - PAD) / MAP_STEPS + 0.4} fill={c.fill} />)}
        <rect x={PAD} y={0} width={W - PAD} height={H - PAD} fill="none" stroke="rgba(255,255,255,.12)" />
        {stock.map((p, i) => <circle key={`s${i}`} cx={px(p.s)} cy={py(p.t)} r={optimised ? 1.6 : 2.3} fill={optimised ? 'rgba(180,180,188,.35)' : '#E4E4E7'} />)}
        {optimised && tuned.map((p, i) => <circle key={`t${i}`} cx={px(p.s)} cy={py(p.t)} r={2.4} fill="#09090B" stroke="#FACC15" strokeWidth={1} />)}
        <text x={PAD + (W - PAD) / 2} y={H - 8} textAnchor="middle" fontSize="10" fill="#8E8E98">Speed</text>
        <text x={10} y={(H - PAD) / 2} textAnchor="middle" fontSize="10" fill="#8E8E98" transform={`rotate(-90 10 ${(H - PAD) / 2})`}>Torque</text>
      </svg>
      <figcaption>
        <span><i className="d stock" />Stock operating points</span>
        {optimised && <span><i className="d tuned" />After the retune</span>}
        <b>{(mean * 100).toFixed(1)} % average motor efficiency</b>
      </figcaption>
    </figure>
  )
}

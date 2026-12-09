import { useId, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Bus, Fleet } from '../lib/fleet/types'
import { useFleetOptional } from '../state/FleetContext'
import { useOpenBus } from './fleet/useOpenBus'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const since = (ym?: string) => (ym ? `${MONTHS[Number(ym.slice(5, 7)) - 1]} ${ym.slice(0, 4)}` : 'age unknown')
/** At most this many rows are drawn at once; a bigger fleet is narrowed with the search box or the depot filter. */
export const PICKER_LIMIT = 100

/** Lets the Overview show any bus of the fleet: its duty class becomes the scenario on screen. The list stays closed until the toggle is pressed, so the panel keeps its form on top.
 *  With no fleet it only points to the Fleet page; it renders nothing outside a FleetProvider. */
export function FleetBusPicker() {
  const ctx = useFleetOptional()
  if (!ctx) return null
  if (!ctx.fleet) return <p className="fbp-empty">Have a fleet? <Link to={`/fleet${window.location.search}`}>Add it on the Fleet page</Link> and any of its buses can be opened here.</p>
  return <Picker fleet={ctx.fleet} selectedId={ctx.selectedId} leave={() => ctx.select(null)} />
}

function Picker({ fleet, selectedId, leave }: { fleet: Fleet; selectedId: string | null; leave: () => void }) {
  const open = useOpenBus()
  const [expanded, setExpanded] = useState(false)
  const [q, setQ] = useState('')
  const [depot, setDepot] = useState('')
  const listId = useId()
  const n = fleet.buses.length
  const classOf = useMemo(() => new Map(fleet.classes.map((c) => [c.id, c])), [fleet.classes])
  const depots = useMemo(() => [...new Set(fleet.buses.map((b) => b.depot))].sort(), [fleet.buses])
  const current = fleet.buses.find((b) => b.id === selectedId)

  const matches = useMemo(() => {
    const t = q.trim().toLowerCase()
    return fleet.buses.filter((b) => (!depot || b.depot === depot) && (!t || `${b.id} ${b.depot} ${b.route}`.toLowerCase().includes(t)))
  }, [fleet.buses, q, depot])
  const shown = matches.slice(0, PICKER_LIMIT)
  const groups = useMemo(() => {
    const m = new Map<string, Bus[]>()
    for (const b of shown) (m.get(b.depot) ?? m.set(b.depot, []).get(b.depot)!).push(b)
    return [...m.entries()]
  }, [shown])

  const choose = (b: Bus) => { if (open(b.id)) { setExpanded(false); setQ('') } }
  const type = (b: Bus) => (classOf.get(b.classId)?.scenario.archetype === '9m' ? '9 m' : '12 m')

  return (
    <section className="fbp" aria-label="Open a bus from your fleet">
      <button type="button" className="fbp-btn" aria-expanded={expanded} aria-controls={listId} onClick={() => setExpanded((e) => !e)}>
        <span className="fbp-t">
          <span className="fbp-k">{fleet.kind === 'sample' ? 'Sample fleet' : 'Your fleet'} · {n.toLocaleString('en-IN')} {n === 1 ? 'bus' : 'buses'}</span>
          <span className="fbp-v">{current ? <><b>{current.id}</b> · {current.depot}</> : 'Pick a bus to view'}</span>
          {current && <span className="fbp-s">{current.route} · {type(current)} · in service {since(current.inServiceMonth)}</span>}
        </span>
        <span className="fbp-chev" aria-hidden="true" />
      </button>

      {expanded && (
        <div className="fbp-pop" id={listId} onKeyDown={(e) => { if (e.key === 'Escape') setExpanded(false) }}>
          <div className="fbp-tools">
            <div className="inp"><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find a bus, depot or route" aria-label="Find a bus, depot or route" autoFocus /></div>
            {depots.length > 1 && (
              <select className="sel" aria-label="Depot" value={depot} onChange={(e) => setDepot(e.target.value)}>
                <option value="">All depots</option>
                {depots.map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            )}
          </div>
          {shown.length === 0
            ? <p className="fbp-none" role="status">No bus matches. Try another id, depot or route.</p>
            : (
              <div className="fbp-list" role="list" aria-label="Buses">
                {groups.map(([d, list]) => (
                  <div key={d} role="group" aria-label={d}>
                    <div className="fbp-g">{d}<span>{list.length}</span></div>
                    {list.map((b) => (
                      <button key={b.id} type="button" role="listitem" className="fbp-row" aria-current={b.id === selectedId ? 'true' : undefined} onClick={() => choose(b)}>
                        <b>{b.id}</b>
                        <span className="fbp-r">{b.route}</span>
                        <span className="fbp-m">{type(b)} · {since(b.inServiceMonth)}</span>
                      </button>
                    ))}
                  </div>
                ))}
              </div>
            )}
          <p className="fbp-foot" role="status">
            {matches.length > PICKER_LIMIT ? `Showing the first ${PICKER_LIMIT} of ${matches.length.toLocaleString('en-IN')} matches. Type to narrow them.` : `${matches.length.toLocaleString('en-IN')} ${matches.length === 1 ? 'bus' : 'buses'}`}
          </p>
        </div>
      )}

      {current && !expanded && <button type="button" className="lnk fbp-leave" onClick={leave}>Stop viewing a fleet bus</button>}
    </section>
  )
}

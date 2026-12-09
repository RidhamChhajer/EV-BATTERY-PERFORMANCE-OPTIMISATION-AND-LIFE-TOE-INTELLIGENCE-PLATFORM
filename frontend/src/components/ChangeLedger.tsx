import type { Change, ChangeKind } from '../lib/powertrain'

export const KIND_LABEL: Record<ChangeKind, string> = { software: 'Software', firmware: 'Firmware', hardware: 'Hardware' }

/** Every change a preset makes to the machine: what part, what it was, what it is now, and what that does. Ticks show how far the apply sequence has got. */
export function ChangeLedger({ changes, done }: { changes: Change[]; done: number }) {
  if (changes.length === 0) return <p className="note">Nothing has been changed. Pick an optimisation to see what it changes on the bus.</p>
  const counts = (['software', 'firmware', 'hardware'] as const).map((k) => ({ k, n: changes.filter((c) => c.kind === k).length }))
  return (
    <div className="ledger">
      <p className="ledger-sum">{counts.filter((c) => c.n).map((c) => <span key={c.k} className={`kind ${c.k}`}>{c.n} {KIND_LABEL[c.k].toLowerCase()}</span>)}</p>
      <ol aria-label="Changes made">
        {changes.map((c, i) => (
          <li key={`${c.subsystem}-${c.parameter}`} className={i < done ? 'on' : ''}>
            <span className={`kind ${c.kind}`}>{KIND_LABEL[c.kind]}</span>
            <b>{c.parameter}</b>
            <span className="chg"><s>{c.from}</s> → <em>{c.to}</em></span>
            <small>{c.effect}</small>
            <i className="tick" aria-label={i < done ? 'Applied' : 'Waiting'} />
          </li>
        ))}
      </ol>
    </div>
  )
}

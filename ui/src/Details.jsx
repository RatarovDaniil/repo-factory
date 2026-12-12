import { shortName } from './graph.js'

const MARK = { added: '+', removed: '−', changed: '~', same: '' }

function Rows({ title, items, empty }) {
  return (
    <>
      <h3>{title}</h3>
      {items.length ? (
        <ul>
          {items.map((item) => (
            <li key={item.key ?? item.name} className={item.status ?? 'same'}>
              <span className="mark">{MARK[item.status ?? 'same']}</span>
              <code>{item.name}</code> <span className="muted">{item.detail}</span>
              {item.was && <div className="muted was">was {item.was}</div>}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">{empty}</p>
      )}
    </>
  )
}

function Status({ status }) {
  return status === 'same' ? null : <span className={`badge ${status}`}>{status === 'added' ? 'new' : status}</span>
}

function ProposalSummary({ data, model, index }) {
  const view = model.views[index]
  const { proposal } = view
  const others = data.proposals
    .map((other, i) => ({ other, shared: model.pairs[index - 1][i] }))
    .filter(({ other }) => other !== proposal)
  const clashing = others.filter(({ shared }) => shared.length)
  return (
    <aside className="details">
      <h2>{shortName(proposal.id)}</h2>
      <p>{proposal.purpose}</p>
      <p className="muted">Revision <code>{proposal.revision.slice(0, 10)}</code></p>
      {view.stale.length > 0 && (
        <div className="callout removed">
          Main has moved on. This proposal cannot be accepted as it is:
          <ul>
            {view.stale.map((item) => (
              <li key={item.key}><code>{item.key.split('/')[1]}</code> expected {item.expected ?? 'new'}, main has {item.found ?? 'nothing'}</li>
            ))}
          </ul>
        </div>
      )}
      <h3>What changes</h3>
      <ul>
        {proposal.changes.map((change) => {
          const [category, id] = [change.key.split('/')[0], change.key.split('/').slice(1).join('/')]
          const status = change.before === null ? 'added' : change.after === null ? 'removed' : 'changed'
          return (
            <li key={change.key} className="change">
              <span className="muted">{category}</span> <code>{id}</code> <Status status={status} />
              <div>{change.intent}</div>
              <div className="muted">{change.files.length} file{change.files.length === 1 ? '' : 's'} touched</div>
            </li>
          )
        })}
      </ul>
      <h3>Against other proposals</h3>
      {!others.length && <p className="muted">No other proposals.</p>}
      {clashing.length > 0 && (
        <ul>
          {clashing.map(({ other, shared }) => (
            <li key={other.revision}>
              <span className="badge removed">overlaps</span> <code>{shortName(other.id)}</code>
              <div className="muted">both touch {shared.map((key) => key.split('/')[1]).join(', ')}; only one can be accepted as written</div>
            </li>
          ))}
        </ul>
      )}
      {others.length > clashing.length && (
        <p className="muted">
          Independent of {others.filter(({ shared }) => !shared.length).map(({ other }) => shortName(other.id)).join(', ')}:
          can be accepted in any order.
        </p>
      )}
    </aside>
  )
}

export default function Details({ data, model, index, selection, onClose }) {
  const view = model.views[index]
  if (!selection || (selection.type === 'object' ? !view.objects[selection.id] : !view.links[selection.id])) {
    if (index > 0) return <ProposalSummary data={data} model={model} index={index} />
    return (
      <aside className="details">
        <p className="muted">Click an object or an arrow to see its details. Pick a proposal on the left to see what it would change.</p>
      </aside>
    )
  }
  if (selection.type === 'relationship') {
    const { link, status, intent } = view.links[selection.id]
    const attributes = Object.entries(link.attributes ?? {}).map(([name, value]) => ({ name, detail: JSON.stringify(value) }))
    return (
      <aside className="details">
        <button className="close" onClick={onClose} aria-label="Close">×</button>
        <h2>{link.source} → {link.target} <Status status={status} /></h2>
        <p><span className="kind">{link.kind}</span></p>
        {intent && <p>{intent}</p>}
        <p className="muted">Relationship <code>{link.id ?? selection.id}</code></p>
        <p className="muted">Iteration <code>{link.iteration}</code></p>
        <Rows title="Attributes" items={attributes} empty="No attributes." />
      </aside>
    )
  }
  const item = view.objects[selection.id]
  const { object, before, status } = item
  const links = Object.values(view.links)
  const describe = (entry, other) => ({ key: entry.id, name: other, detail: entry.link.kind, status: entry.status })
  const outgoing = links.filter(({ link }) => link.source === object.id).map((entry) => describe(entry, entry.link.target))
  const incoming = links.filter(({ link }) => link.target === object.id).map((entry) => describe(entry, entry.link.source))
  return (
    <aside className="details">
      <button className="close" onClick={onClose} aria-label="Close">×</button>
      <h2>{object.id} <Status status={status} /></h2>
      <p><span className="kind">{object.kind}</span></p>
      {item.intent && <p>{item.intent}</p>}
      <p className="muted">
        Iteration {status === 'changed' && <><code>{before.iteration}</code> → </>}<code>{object.iteration}</code>
      </p>
      <Rows title="Fields" items={item.fields} empty="No fields." />
      <Rows title="Operations" items={item.operations} empty="No operations." />
      <Rows title="Relies on" items={outgoing} empty="Nothing." />
      <Rows title="Relied on by" items={incoming} empty="Nothing." />
    </aside>
  )
}

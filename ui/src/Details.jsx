import { useState } from 'react'
import { evidenceText, roleOf, shortName } from './graph.js'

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
              {item.evidence && (
                <div className={`was evidence ${item.evidence.state}`}>
                  <span className={`dot ${item.evidence.state}`} /> {evidenceText(item.evidence)}
                  {item.evidence.codeChanged && !item.evidence.testsChanged && ' · code changed, tests not touched'}
                </div>
              )}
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

const DECISION = { approve: { text: 'approved', tone: 'added' }, deny: { text: 'denied', tone: 'removed' } }

function Decision({ value }) {
  const shown = DECISION[value]
  return shown ? <span className={`badge ${shown.tone}`}>{shown.text}</span> : null
}

function ReviewButtons({ onReview, revision, item, current, small }) {
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState(null)
  const act = async (decision) => {
    setBusy(true)
    setProblem(null)
    try {
      await onReview(revision, decision, item)
    } catch (error) {
      setProblem(error.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={`review-buttons${small ? ' small' : ''}`}>
      <button className="approve" disabled={busy || current === 'approve'} onClick={() => act('approve')}>Approve</button>
      <button className="deny" disabled={busy || current === 'deny'} onClick={() => act('deny')}>Deny</button>
      {problem && <div className="callout removed">{problem}</div>}
    </div>
  )
}

function ProposalSummary({ data, model, index, onReview }) {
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
      <h3>Review</h3>
      <p>
        Whole proposal: {proposal.review?.whole ? <Decision value={proposal.review.whole} /> : <span className="muted">not decided</span>}
      </p>
      {proposal.review?.actor && Object.keys(proposal.review.items ?? {}).length > 0 && (
        <p className="muted">Last decision recorded by {proposal.review.actor}.</p>
      )}
      {onReview ? (
        <>
          <ReviewButtons onReview={onReview} revision={proposal.revision} current={proposal.review?.whole} />
          <p className="muted note">
            Recorded in this project's local Git as {data.reviewer}. A decision on the whole proposal covers every item;
            deciding one item below clears it. Accepting is a separate step: <code>factory accept</code>.
          </p>
        </>
      ) : (
        <p className="muted note">Read-only snapshot. Start the page with <code>npm run app</code> to record decisions.</p>
      )}
      <h3>What changes</h3>
      <ul>
        {proposal.changes.map((change) => {
          const [category, id] = [change.key.split('/')[0], change.key.split('/').slice(1).join('/')]
          const status = change.before === null ? 'added' : change.after === null ? 'removed' : 'changed'
          return (
            <li key={change.key} className="change">
              <span className="muted">{category}</span> <code>{id}</code> <Status status={status} />
              <Decision value={proposal.review?.items?.[change.key]} />
              <div>{change.intent}</div>
              <div className="muted">{change.files.length} file{change.files.length === 1 ? '' : 's'} touched</div>
              {onReview && (
                <ReviewButtons small onReview={onReview} revision={proposal.revision} item={change.key}
                  current={proposal.review?.items?.[change.key]} />
              )}
            </li>
          )
        })}
      </ul>
      <h3>Test evidence</h3>
      {!view.testsRun ? (
        <p className="muted">Tests were not run for this proposal.</p>
      ) : !view.checked ? (
        <p className="muted">This proposal adds or changes no operations.</p>
      ) : !view.concerns.length ? (
        <p><span className="dot passed" /> All {view.checked} added or changed operation{view.checked === 1 ? ' has' : 's have'} passing tests.</p>
      ) : (
        <>
          <p>{view.concerns.length} of {view.checked} added or changed operation{view.checked === 1 ? '' : 's'} lack passing tests:</p>
          <ul>
            {view.concerns.map((concern) => (
              <li key={`${concern.object}.${concern.operation}`}>
                <span className={`dot ${concern.evidence.state}`} /> <code>{concern.object}.{concern.operation}</code>{' '}
                <span className="muted">{evidenceText(concern.evidence)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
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

export default function Details({ data, model, index, selection, onClose, onReview }) {
  const view = model.views[index]
  if (!selection || (selection.type === 'object' ? !view.objects[selection.id] : !view.links[selection.id])) {
    if (index > 0) return <ProposalSummary key={view.proposal.revision} data={data} model={model} index={index} onReview={onReview} />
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
      <p><span className={`kind role-${roleOf(object)}`}>{roleOf(object)}</span></p>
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

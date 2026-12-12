import { shortName } from './graph.js'

function reviewLabel(review) {
  if (review?.whole === 'approve') return { text: 'approved', tone: 'added' }
  if (review?.whole === 'deny') return { text: 'denied', tone: 'removed' }
  return { text: 'not reviewed', tone: 'plain' }
}

export default function Sidebar({ data, model, index, onSelect }) {
  const chosen = index - 1
  return (
    <nav className="sidebar">
      <button className={`entry${index === 0 ? ' active' : ''}`} onClick={() => onSelect(0)}>
        <div className="entry-title">Accepted</div>
        <div className="muted">What is on the main branch now</div>
      </button>
      <h3>Pending proposals</h3>
      {!data.proposals.length && <p className="muted pad">None.</p>}
      {data.proposals.map((proposal, i) => {
        const review = reviewLabel(proposal.review)
        const shared = chosen >= 0 && chosen !== i ? model.pairs[chosen][i] : null
        const stale = model.views[i + 1].stale.length > 0
        return (
          <button key={proposal.revision} className={`entry${index === i + 1 ? ' active' : ''}`} onClick={() => onSelect(i + 1)}>
            <div className="entry-title">{shortName(proposal.id)}</div>
            <div className="muted">{proposal.purpose}</div>
            <div className="chips">
              <span className="chip">{proposal.changes.length} item{proposal.changes.length === 1 ? '' : 's'}</span>
              <span className={`chip ${review.tone}`}>{review.text}</span>
              {stale && <span className="chip removed" title="Main has moved on since this proposal was prepared">out of date</span>}
              {shared && (shared.length
                ? <span className="chip removed" title={shared.join(', ')}>overlaps on {shared.map((key) => key.split('/')[1]).join(', ')}</span>
                : <span className="chip added">independent</span>)}
            </div>
          </button>
        )
      })}
    </nav>
  )
}

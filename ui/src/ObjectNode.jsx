import { Handle, Position } from '@xyflow/react'
import { COMPACT_WIDTH, NODE_WIDTH, evidenceText, roleOf, splitIteration } from './graph.js'

const MARK = { added: '+', removed: '−', changed: '~', same: '' }

function Section({ title, items }) {
  if (!items.length) return null
  return (
    <div className="section">
      <div className="section-title">{title}</div>
      {items.map((item) => (
        <div className={`row ${item.status}`} key={item.name}>
          <span className="mark">{MARK[item.status]}</span>
          <span className="row-name">{item.name}</span>
          <span className="row-detail" title={item.was ? `was ${item.was}` : item.detail}>{item.detail}</span>
          {item.evidence && item.evidence.state !== 'unknown' && (
            <span className={`dot ${item.evidence.state}`} title={evidenceText(item.evidence)} />
          )}
        </div>
      ))}
    </div>
  )
}

export default function ObjectNode({ data, selected }) {
  const { object: view, comparing, compact, vertical } = data
  const { object, before, status } = view
  const { count, digest } = splitIteration(object.iteration)
  const previous = status === 'changed' ? splitIteration(before.iteration).count : null
  const classes = ['object-node', status, selected ? 'selected' : '', comparing && status === 'same' ? 'dimmed' : '']
  return (
    <div className={classes.join(' ')} style={{ width: compact ? COMPACT_WIDTH : NODE_WIDTH }}>
      <Handle type="target" position={vertical ? Position.Top : Position.Left} isConnectable={false} />
      {compact ? (
        <div className="node-compact">
          <div className="node-name">{object.id}</div>
          <div className="counts">
            v{count} · {view.fields.length} field{view.fields.length === 1 ? '' : 's'} · {view.operations.length} operation{view.operations.length === 1 ? '' : 's'}
          </div>
        </div>
      ) : (
        <>
          <div className="node-header">
            <div className="node-name">
              {object.id}
              {status !== 'same' && <span className={`badge ${status}`}>{status === 'added' ? 'new' : status}</span>}
            </div>
            <div className="node-meta">
              <span className={`kind role-${roleOf(object)}`}>{roleOf(object)}</span>
              <span className="iteration" title={`iteration ${object.iteration}`}>
                {previous && <span className="digest">v{previous} → </span>}
                v{count}
                <span className="digest"> {digest?.slice(0, 7)}</span>
              </span>
            </div>
          </div>
          <Section title="Fields" items={view.fields} />
          <Section title="Operations" items={view.operations} />
        </>
      )}
      <Handle type="source" position={vertical ? Position.Bottom : Position.Right} isConnectable={false} />
    </div>
  )
}

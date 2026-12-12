import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Background, Controls, ReactFlow } from '@xyflow/react'
import Details from './Details.jsx'
import ObjectNode from './ObjectNode.jsx'
import Sidebar from './Sidebar.jsx'
import { buildModel, flowElements, shortName } from './graph.js'

const nodeTypes = { object: ObjectNode }

export default function App() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [index, setIndex] = useState(0)
  const [selection, setSelection] = useState(null)
  const [detailed, setDetailed] = useState(null)

  // Live data from `npm run app` when it is there, otherwise the file written by `npm run data`.
  const load = useCallback(async () => {
    const read = async (url) => {
      const response = await fetch(url)
      if (!response.ok) {
        const detail = await response.json().catch(() => null)
        throw new Error(detail?.error ?? `${url}: ${response.status}`)
      }
      return response.json()
    }
    const probe = await fetch('./api/data', { method: 'HEAD' }).catch(() => null)
    const live = probe && (probe.headers.get('content-type') ?? '').includes('application/json')
    return read(live ? './api/data' : './data.json')
  }, [])

  const selected = useRef(null) // revision of the proposal on screen, to keep it selected across reloads
  const refresh = useCallback(async () => {
    const loaded = await load()
    setData(loaded)
    const found = loaded.proposals.findIndex((proposal) => proposal.revision === selected.current)
    setIndex(found + 1)
    return loaded
  }, [load])

  useEffect(() => {
    load()
      .then((loaded) => {
        setData(loaded)
        const wanted = new URLSearchParams(window.location.search).get('proposal')
        const found = loaded.proposals.findIndex((proposal) => shortName(proposal.id) === wanted)
        if (found >= 0) {
          selected.current = loaded.proposals[found].revision
          setIndex(found + 1)
        }
      })
      .catch((problem) => setError(String(problem.message ?? problem)))
  }, [load])

  const review = useCallback(async (revision, decision, item) => {
    const response = await fetch('./api/review', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ revision, decision, ...(item ? { item } : {}) }),
    })
    const result = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(result.error ?? `review failed: ${response.status}`)
    await refresh()
  }, [refresh])

  const model = useMemo(() => (data ? buildModel(data) : null), [data])
  // Small projects open every card; larger ones start with names only, so the shape stays readable.
  const showDetails = detailed ?? (data ? Object.keys(data.catalog.objects).length <= 6 : false)
  const flow = useMemo(() => (model ? flowElements(model, index, showDetails) : null), [model, index, showDetails])

  if (error) {
    return (
      <main className="message">
        <h1>Nothing to show yet</h1>
        <p>Start with <code>npm run app -- path/to/project</code>, or write a snapshot with <code>npm run data -- path/to/project</code> and reload.</p>
        <p className="muted">{error}</p>
      </main>
    )
  }
  if (!flow) return <main className="message"><p className="muted">Loading…</p></main>

  const view = model.views[index] ?? model.views[0]
  const objects = Object.keys(view.objects).length
  const relationships = Object.keys(view.links).length
  return (
    <div className="app">
      <header className="bar">
        <strong>{data.project ?? 'Project'}</strong>
        <span className="muted">
          {index === 0 ? 'accepted' : `accepted + ${shortName(view.proposal.id)}`} · {objects} object{objects === 1 ? '' : 's'} ·{' '}
          {relationships} relationship{relationships === 1 ? '' : 's'}
        </span>
        <label className="toggle">
          <input type="checkbox" checked={showDetails} onChange={(event) => setDetailed(event.target.checked)} />
          Show fields and operations on every card
        </label>
        {index > 0 && (
          <span className="legend">
            <span className="badge added">new</span>
            <span className="badge changed">changed</span>
            <span className="badge removed">removed</span>
          </span>
        )}
      </header>
      <Sidebar data={data} model={model} index={index} onSelect={(next) => {
        selected.current = next > 0 ? data.proposals[next - 1].revision : null
        setIndex(next)
        setSelection(null)
      }} />
      <div className="canvas">
        {objects ? (
          <ReactFlow
            key={`${index}-${showDetails}`}
            defaultNodes={flow.nodes}
            defaultEdges={flow.edges}
            nodeTypes={nodeTypes}
            nodesConnectable={false}
            edgesReconnectable={false}
            deleteKeyCode={null}
            fitView
            fitViewOptions={{ padding: 0.1, maxZoom: 1, ...(flow.focus?.length ? { nodes: flow.focus } : {}) }}
            minZoom={0.1}
            colorMode="system"
            onNodeClick={(_, node) => setSelection({ type: 'object', id: node.id })}
            onEdgeClick={(_, edge) => setSelection({ type: 'relationship', id: edge.id })}
            onPaneClick={() => setSelection(null)}
          >
            <Background />
            <Controls showInteractive={false} />
          </ReactFlow>
        ) : (
          <main className="message"><p className="muted">This project has no objects yet.</p></main>
        )}
      </div>
      <Details data={data} model={model} index={index} selection={selection} onClose={() => setSelection(null)} onReview={data.live ? review : null} />
    </div>
  )
}

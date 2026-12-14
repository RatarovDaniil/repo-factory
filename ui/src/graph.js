// Turns factory data into what the page draws: one "view" per choice (accepted, or one proposal
// laid over accepted), and one shared layout so objects keep their place between views.
import dagre from '@dagrejs/dagre'
import { MarkerType } from '@xyflow/react'

export const NODE_WIDTH = 290
export const COMPACT_WIDTH = 230
const COMPACT_HEIGHT = 70
const HEADER = 58
const SECTION = 26
const ROW = 22
const PADDING = 14

export function shortName(id) {
  return id.replace(/-[0-9a-f]{32}$/, '')
}

export function splitIteration(iteration) {
  const [count, digest] = String(iteration ?? '').split('-')
  return { count, digest }
}

// What the card calls an object: its role for application objects, otherwise its kind.
export function roleOf(object) {
  return object.kind === 'application' ? object.role ?? 'data' : object.kind
}

function plainRows(object) {
  if (!object) return { fields: [], operations: [] }
  if (object.kind === 'application') {
    const unique = new Set((object.unique ?? []).filter((names) => names.length === 1).flat())
    const together = (object.unique ?? []).filter((names) => names.length > 1)
    return {
      fields: [
        ...object.fields.map((field) => ({ name: field.name, detail: field.type + (unique.has(field.name) ? ', unique' : '') })),
        ...together.map((names) => ({ name: names.join(' + '), detail: 'unique together' })),
        ...(object.settings ?? []).map((setting) => ({
          name: `setting ${setting.name}`,
          detail: setting.type + (setting.default == null ? '' : ` = ${JSON.stringify(setting.default)}`),
        })),
      ],
      operations: object.operations.map((operation) => {
        const input = Array.isArray(operation.input) ? Object.fromEntries(operation.input) : operation.input
        return { name: operation.name, detail: `(${Object.keys(input).join(', ')}) → ${operation.output}`, input }
      }),
    }
  }
  const fields = Object.entries(object.fields ?? {}).map(([name, value]) => ({ name, detail: JSON.stringify(value) }))
  return { fields, operations: [] }
}

function signature(row) {
  return row.input ? `${JSON.stringify(row.input)} ${row.detail}` : row.detail
}

// Rows of `after` compared with `before`: each row is same, added, removed or changed.
function diffRows(before, after) {
  const old = new Map(before.map((row) => [row.name, row]))
  const result = after.map((row) => {
    const was = old.get(row.name)
    old.delete(row.name)
    if (!was) return { ...row, status: 'added' }
    return signature(was) === signature(row) ? { ...row, status: 'same' } : { ...row, status: 'changed', was: was.detail }
  })
  return [...result, ...[...old.values()].map((row) => ({ ...row, status: 'removed' }))]
}

function snake(name) {
  return name.replace(/(?<!^)(?=[A-Z])/g, '_').toLowerCase()
}

// What the tests say about one operation in one snapshot.
// state: passed, failed, unwritten (still the generated stub), none (no tests), unknown (tests were not run).
function evidence(objectId, operation, results, touched) {
  const folder = `objects/${snake(objectId)}`
  const file = `${folder}/tests/${operation}_test.py`
  const tests = results?.[file] ?? []
  const failed = tests.filter((test) => test.outcome === 'failed')
  const state = !results ? 'unknown'
    : !tests.length ? 'none'
    : failed.length && failed.every((test) => /write the tests for/.test(test.message ?? '')) ? 'unwritten'
    : failed.length ? 'failed' : 'passed'
  return {
    state,
    tests,
    codeChanged: touched.has(`${folder}/operations/${operation}.py`),
    testsChanged: touched.has(file),
  }
}

export function evidenceText(item) {
  const { state, tests } = item
  const failed = tests.filter((test) => test.outcome === 'failed')
  if (state === 'unknown') return 'tests were not run'
  if (state === 'none') return 'no tests'
  if (state === 'unwritten') return 'tests not written yet'
  if (state === 'failed') return `${failed.length} of ${tests.length} test${tests.length === 1 ? '' : 's'} fail: ${failed.map((test) => test.name).join(', ')}`
  return `${tests.length} test${tests.length === 1 ? '' : 's'} pass`
}

function describeObject(id, before, after, results, touched) {
  const status = !before ? 'added' : !after ? 'removed' : before.iteration === after.iteration ? 'same' : 'changed'
  const a = plainRows(before)
  const b = plainRows(after)
  return {
    id,
    status,
    object: after ?? before,
    before,
    fields: diffRows(a.fields, b.fields),
    operations: diffRows(a.operations, b.operations).map((row) =>
      row.status === 'removed' ? row : { ...row, evidence: evidence(id, row.name, results, touched) },
    ),
  }
}

// What the accepted branch would hold if this proposal were applied now.
function overlay(catalog, proposal) {
  const objects = { ...catalog.objects }
  const relationships = { ...catalog.relationships }
  const stale = []
  for (const change of proposal.changes) {
    const [category, ...rest] = change.key.split('/')
    const id = rest.join('/')
    const items = category === 'object' ? objects : relationships
    const current = items[id]?.iteration ?? null
    if (current !== change.before) stale.push({ key: change.key, expected: change.before, found: current })
    if (change.after_state) items[id] = { ...change.after_state, id, key: change.key }
    else delete items[id]
  }
  return { objects, relationships, stale }
}

function makeView(catalog, proposal, acceptedTests) {
  const next = proposal ? overlay(catalog, proposal) : { ...catalog, stale: [] }
  const intents = Object.fromEntries((proposal?.changes ?? []).map((change) => [change.key, change.intent]))
  const ids = new Set([...Object.keys(catalog.objects), ...Object.keys(next.objects)])
  const results = proposal ? proposal.tests : acceptedTests
  const touched = new Set((proposal?.changes ?? []).flatMap((change) => change.files))
  const objects = {}
  for (const id of ids) {
    objects[id] = {
      ...describeObject(id, catalog.objects[id], next.objects[id], results, touched),
      intent: intents[`object/${id}`],
    }
  }
  const links = {}
  for (const id of new Set([...Object.keys(catalog.relationships), ...Object.keys(next.relationships)])) {
    const before = catalog.relationships[id]
    const after = next.relationships[id]
    const status = !before ? 'added' : !after ? 'removed' : before.iteration === after.iteration ? 'same' : 'changed'
    links[id] = { id, status, link: after ?? before, intent: intents[`relationship/${id}`] }
  }
  // Operations this proposal adds or changes, or whose code it edits, that lack passing tests.
  const concerns = []
  let checked = 0
  for (const object of Object.values(objects)) {
    for (const row of object.operations) {
      if (!proposal || !row.evidence || !(row.status !== 'same' || row.evidence.codeChanged)) continue
      checked += 1
      if (row.evidence.state !== 'passed') concerns.push({ object: object.id, operation: row.name, evidence: row.evidence })
    }
  }
  return { proposal, objects, links, stale: next.stale, concerns, checked, testsRun: Boolean(results) }
}

// Two proposals overlap when they change the same item, or one relies on an item the other changes.
function overlaps(a, b) {
  const keys = (proposal) => new Set(proposal.changes.map((change) => change.key))
  const [ka, kb] = [keys(a), keys(b)]
  const shared = [...ka].filter((key) => kb.has(key))
  const pinned = [
    ...Object.keys(a.requires ?? {}).filter((key) => kb.has(key)),
    ...Object.keys(b.requires ?? {}).filter((key) => ka.has(key)),
  ]
  return [...new Set([...shared, ...pinned])]
}

function height(view) {
  const section = (items) => (items.length ? SECTION + items.length * ROW : 0)
  return HEADER + section(view.fields) + section(view.operations) + PADDING
}

export function buildModel(data) {
  const views = [
    makeView(data.catalog, null, data.tests),
    ...data.proposals.map((proposal) => makeView(data.catalog, proposal, data.tests)),
  ]

  const heights = {}
  const touched = new Set()
  for (const view of views) {
    for (const [id, object] of Object.entries(view.objects)) {
      heights[id] = Math.max(heights[id] ?? 0, height(object))
      if (object.status !== 'same') touched.add(id)
    }
  }
  // Three layouts: every card open, every card closed, and only the objects some proposal touches open.
  const layout = (open, rankdir = 'LR') => {
    const graph = new dagre.graphlib.Graph({ multigraph: true })
    graph.setGraph({ rankdir, nodesep: 24, ranksep: 70, marginx: 24, marginy: 24 })
    graph.setDefaultEdgeLabel(() => ({}))
    for (const [id, value] of Object.entries(heights)) {
      graph.setNode(id, open(id) ? { width: NODE_WIDTH, height: value } : { width: COMPACT_WIDTH, height: COMPACT_HEIGHT })
    }
    for (const view of views) {
      for (const { id, link } of Object.values(view.links)) {
        if (heights[link.source] && heights[link.target] && !graph.hasEdge(link.source, link.target, id)) {
          graph.setEdge(link.source, link.target, {}, id)
        }
      }
    }
    dagre.layout(graph)
    const positions = {}
    for (const id of Object.keys(heights)) {
      const box = graph.node(id)
      positions[id] = { x: box.x - box.width / 2, y: box.y - box.height / 2 }
    }
    return positions
  }
  const positions = { detailed: layout(() => true), closed: layout(() => false, 'TB'), compact: layout((id) => touched.has(id)) }
  const kinds = new Set(views.flatMap((view) => Object.values(view.links).map(({ link }) => link.kind)))

  const pairs = data.proposals.map((a, i) => data.proposals.map((b, j) => (i === j ? [] : overlaps(a, b))))
  return { views, positions, pairs, labelEveryLink: kinds.size > 1 }
}

const EDGE_COLOR = { added: 'var(--added)', removed: 'var(--removed)', changed: 'var(--changed)' }

export function flowElements(model, index, detailed) {
  const view = model.views[index]
  const comparing = index > 0
  const which = detailed ? 'detailed' : comparing ? 'compact' : 'closed'
  const positions = model.positions[which]
  const vertical = which === 'closed' // closed cards stack top to bottom, which fits a screen better
  const nodes = Object.values(view.objects).map((object) => ({
    id: object.id,
    type: 'object',
    position: positions[object.id],
    data: { object, comparing, vertical, compact: !detailed && object.status === 'same' },
  }))
  // In a proposal, start on what changes and what touches it, not on the whole graph.
  const changed = new Set(nodes.filter((node) => node.data.object.status !== 'same').map((node) => node.id))
  const focus = new Set(changed)
  for (const { link, status } of Object.values(view.links)) {
    if (status !== 'same' || changed.has(link.source)) focus.add(link.target)
    if (status !== 'same' || changed.has(link.target)) focus.add(link.source)
  }
  const edges = Object.values(view.links)
    .filter(({ link }) => view.objects[link.source] && view.objects[link.target])
    .map(({ id, link, status }) => {
      const color = EDGE_COLOR[status]
      return {
        id,
        source: link.source,
        target: link.target,
        label: status === 'same' ? (model.labelEveryLink ? link.kind : undefined) : `${status === 'added' ? '+ ' : status === 'removed' ? '− ' : '~ '}${link.kind}`,
        animated: status === 'added',
        style: {
          ...(color ? { stroke: color, strokeWidth: 2 } : {}),
          ...(status === 'removed' ? { strokeDasharray: '6 4' } : {}),
          ...(comparing && status === 'same' ? { opacity: 0.35 } : {}),
        },
        labelStyle: color ? { fill: color, fontWeight: 600 } : comparing ? { opacity: 0.5 } : undefined,
        markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18, ...(color ? { color } : {}) },
      }
    })
  return { nodes, edges, focus: comparing ? [...focus].filter((id) => view.objects[id]).map((id) => ({ id })) : null }
}

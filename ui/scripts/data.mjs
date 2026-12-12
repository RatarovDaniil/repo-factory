// Writes public/data.json for one project, for the read-only page.
// Usage: npm run data -- <project-dir> [--remote origin]
// Environment: FACTORY (factory executable, default `factory`), PYTHON (a Python with pytest,
// default the one next to FACTORY, else python3), ACCEPTED (accepted branch, default main),
// NO_TESTS=1 (skip running tests).
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { collect, settings } from './collect.mjs'

const [project, ...extra] = process.argv.slice(2)
if (!project) {
  console.error('usage: npm run data -- <project-dir> [--remote origin]')
  process.exit(2)
}
let data
try {
  data = collect(settings(project, extra))
} catch (error) {
  console.error(error.message)
  process.exit(1)
}
const target = resolve(dirname(fileURLToPath(import.meta.url)), '../public/data.json')
mkdirSync(dirname(target), { recursive: true })
writeFileSync(target, JSON.stringify(data, null, 2) + '\n')
const count = (items) => Object.keys(items).length
console.log(
  `wrote ${target}: ${count(data.catalog.objects)} object(s), ${count(data.catalog.relationships)} relationship(s), ` +
    `${data.proposals.length} pending proposal(s)`,
)

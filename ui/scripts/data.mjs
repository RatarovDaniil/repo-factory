// Writes public/data.json for one project: the accepted catalog and every pending proposal.
// Usage: npm run data -- <project-dir> [--remote origin]
// Set FACTORY to the factory executable if it is not on PATH.
import { execFileSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { basename, dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const [project, ...extra] = process.argv.slice(2)
if (!project) {
  console.error('usage: npm run data -- <project-dir> [--remote origin]')
  process.exit(2)
}
const root = resolve(process.env.INIT_CWD ?? '.', project)
const factory = process.env.FACTORY ?? 'factory'

function run(...args) {
  try {
    return JSON.parse(execFileSync(factory, ['-C', root, ...args, ...extra], { encoding: 'utf8', maxBuffer: 1 << 28 }))
  } catch (error) {
    console.error(error.stderr || error.message)
    process.exit(1)
  }
}

const catalog = run('catalog')
const proposals = run('proposals').map((row) => {
  // The source diff stays out on purpose: this view is about objects, not code.
  const { diff, ...detail } = run('inspect', row.revision)
  return { id: row.id, ...detail }
})
const target = resolve(dirname(fileURLToPath(import.meta.url)), '../public/data.json')
mkdirSync(dirname(target), { recursive: true })
writeFileSync(target, JSON.stringify({ project: basename(root), catalog, proposals }, null, 2) + '\n')
const count = (items) => Object.keys(items).length
console.log(
  `wrote ${target}: ${count(catalog.objects)} object(s), ${count(catalog.relationships)} relationship(s), ` +
    `${proposals.length} pending proposal(s)`,
)

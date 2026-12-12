// Starts the page against one project, live: data is read on each load, and review decisions
// made in the page are recorded with `factory review` in that project's local Git refs.
// Usage: npm run app -- <project-dir>
import { spawnSync } from 'node:child_process'
import { createServer } from 'vite'
import factoryApi from './api.mjs'
import { settings } from './collect.mjs'

const [project] = process.argv.slice(2)
if (!project) {
  console.error('usage: npm run app -- <project-dir>')
  process.exit(2)
}
const config = settings(project)
const git = (key) => spawnSync('git', ['-C', config.root, 'config', key], { encoding: 'utf8' }).stdout.trim()
const reviewer = process.env.REVIEWER ?? (git('user.name') || 'local reviewer')
const server = await createServer({ plugins: [factoryApi(config, reviewer)], server: { host: '127.0.0.1' } })
await server.listen()
console.log(`Project: ${config.root}\nReviewing as: ${reviewer}`)
server.printUrls()

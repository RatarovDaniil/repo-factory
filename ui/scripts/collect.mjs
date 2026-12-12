// Collects what the page shows for one project: the accepted catalog, every pending proposal,
// and test results for each. Running tests executes the project's and each proposal's code here.
import { execFileSync, spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { basename, dirname, join, resolve } from 'node:path'

export function settings(projectDir, extra = []) {
  const root = resolve(process.env.INIT_CWD ?? '.', projectDir)
  const factory = process.env.FACTORY ? (process.env.FACTORY.includes('/') ? resolve(process.env.INIT_CWD ?? '.', process.env.FACTORY) : process.env.FACTORY) : 'factory'
  const beside = resolve(dirname(factory), 'python')
  const python = process.env.PYTHON ?? (factory.includes('/') && existsSync(beside) ? beside : 'python3')
  return { root, factory, python, extra, accepted: process.env.ACCEPTED ?? 'main', tests: !process.env.NO_TESTS }
}

export function factoryJson(config, ...args) {
  try {
    const output = execFileSync(config.factory, ['-C', config.root, ...args, ...config.extra], {
      encoding: 'utf8', maxBuffer: 1 << 28, stdio: 'pipe',
    })
    return JSON.parse(output)
  } catch (error) {
    throw new Error(String(error.stderr || error.message).trim())
  }
}

function attribute(tag, name) {
  const found = tag.match(new RegExp(`\\b${name}="([^"]*)"`))
  return found ? found[1].replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&') : ''
}

// Test results of one snapshot, by test file: { "objects/board/tests/create_test.py": [{ name, outcome }] }.
function testResults(config, reference) {
  if (!config.tests) return null
  const work = mkdtempSync(join(tmpdir(), 'factory-ui-'))
  try {
    const copy = join(work, 'copy')
    factoryJson(config, 'checkout', reference, copy)
    const report = join(work, 'report.xml')
    spawnSync(config.python, ['-m', 'pytest', '-q', '--rootdir', copy, '-p', 'no:cacheprovider', `--junitxml=${report}`, copy],
      { cwd: copy, encoding: 'utf8' })
    if (!existsSync(report)) return null
    const files = {}
    for (const [, tag, body] of readFileSync(report, 'utf8').matchAll(/<testcase\b([^>]*?)(?:\/>|>([\s\S]*?)<\/testcase>)/g)) {
      const file = attribute(tag, 'classname').replace(/\./g, '/') + '.py'
      const outcome = /<(failure|error)\b/.test(body ?? '') ? 'failed' : /<skipped\b/.test(body ?? '') ? 'skipped' : 'passed'
      const message = outcome === 'failed' ? attribute((body.match(/<(?:failure|error)\b[^>]*>/) ?? [''])[0], 'message') : ''
      ;(files[file] ??= []).push({ name: attribute(tag, 'name'), outcome, ...(message ? { message: message.slice(0, 200) } : {}) })
    }
    return files
  } catch (error) {
    console.error(`tests for ${reference}: ${error.message}`)
    return null
  } finally {
    rmSync(work, { recursive: true, force: true })
    spawnSync('git', ['-C', config.root, 'worktree', 'prune'])
  }
}

const cache = new Map() // test results by revision; a revision's tests never change

export function collect(config) {
  const tested = (key, reference) => {
    if (!cache.has(key)) cache.set(key, testResults(config, reference))
    return cache.get(key)
  }
  const catalog = factoryJson(config, 'catalog')
  const head = spawnSync('git', ['-C', config.root, 'rev-parse', config.accepted], { encoding: 'utf8' }).stdout.trim()
  const proposals = factoryJson(config, 'proposals').map((row) => {
    // The source diff stays out on purpose: this view is about objects, not code.
    const { diff, ...detail } = factoryJson(config, 'inspect', row.revision)
    return { id: row.id, ...detail, tests: tested(row.revision, row.revision) }
  })
  return { project: basename(config.root), catalog, tests: tested(head || config.accepted, config.accepted), proposals }
}

// A Vite plugin that serves one project's live data and records review decisions.
// It only ever runs `factory` in the project given at start-up, and only answers this machine.
import { collect, factoryJson } from './collect.mjs'

const ITEM = /^(object|relationship)\/[A-Za-z0-9][A-Za-z0-9._-]*$/

function send(response, status, body) {
  response.statusCode = status
  response.setHeader('Content-Type', 'application/json')
  response.setHeader('Cache-Control', 'no-store')
  response.end(JSON.stringify(body))
}

function readBody(request) {
  return new Promise((resolve, reject) => {
    let text = ''
    request.on('data', (chunk) => {
      text += chunk
      if (text.length > 10_000) reject(new Error('request too large'))
    })
    request.on('end', () => {
      try {
        resolve(JSON.parse(text || '{}'))
      } catch {
        reject(new Error('expected JSON'))
      }
    })
    request.on('error', reject)
  })
}

// A page on another site must not be able to record a review through the reader's browser.
function sameSite(request) {
  const host = request.headers.host ?? ''
  const origin = request.headers.origin
  const local = /^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(host)
  return local && (!origin || origin === `http://${host}`)
}

export default function factoryApi(config, reviewer) {
  const handle = async (request, response, next) => {
    const path = (request.url ?? '').split('?')[0]
    if (!path.startsWith('/api/')) return next()
    if (!sameSite(request)) return send(response, 403, { error: 'requests are accepted from this machine only' })
    try {
      if (path === '/api/data' && request.method === 'HEAD') return send(response, 200, {})
      if (path === '/api/data' && request.method === 'GET') {
        return send(response, 200, { ...collect(config), live: true, reviewer })
      }
      if (path === '/api/review' && request.method === 'POST') {
        if (!(request.headers['content-type'] ?? '').startsWith('application/json')) {
          return send(response, 415, { error: 'expected JSON' })
        }
        const { revision, decision, item } = await readBody(request)
        if (!/^[0-9a-f]{40}$/.test(revision ?? '') || !['approve', 'deny'].includes(decision) || (item != null && !ITEM.test(item))) {
          return send(response, 400, { error: 'expected a revision, a decision of approve or deny, and optionally an item key' })
        }
        const args = ['review', revision, decision, '--actor', reviewer, ...(item ? ['--item', item] : [])]
        return send(response, 200, { review: factoryJson({ ...config, extra: [] }, ...args) })
      }
      return send(response, 404, { error: 'unknown request' })
    } catch (error) {
      return send(response, 500, { error: error.message })
    }
  }
  return {
    name: 'factory-api',
    configureServer: (server) => { server.middlewares.use(handle) },
    configurePreviewServer: (server) => { server.middlewares.use(handle) },
  }
}

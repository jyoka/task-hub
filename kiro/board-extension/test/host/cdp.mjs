// A small Chrome DevTools Protocol client for test/host/decide.mjs: the window of an IDE started with
// --remote-debugging-port=0, and the Webviews in it. Node's own WebSocket, no packages.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

export const sleep = ms => new Promise(r => setTimeout(r, ms))
// What `get` gives once it is truthy, asked again every few ms; undefined after `ms`.
export const until = async (get, ms = 8000, every = 25) => {
  const end = Date.now() + ms
  for (;;) {
    const got = await Promise.resolve().then(get).catch(() => undefined)
    if (got) return got
    if (Date.now() > end) return undefined
    await sleep(every)
  }
}

const CALL_MS = 10_000

// The browser's connection, once the IDE of this profile (`user`) has written its port there.
export const connect = async (user, ms) => {
  const at = await until(() => {
    const lines = readFileSync(join(user, 'DevToolsActivePort'), 'utf8').split('\n') // the port, and the path
    return lines[1] && lines
  }, ms, 100)
  if (!at) throw new Error('the IDE did not open its debugging port')
  const socket = new WebSocket(`ws://127.0.0.1:${at[0]}${at[1]}`)
  await new Promise((resolve, reject) => {
    socket.onopen = resolve
    socket.onerror = () => reject(new Error('no connection to the debugging port'))
  })
  const waiting = new Map()
  let last = 0
  const send = (method, params = {}, sessionId = undefined) => new Promise((resolve, reject) => {
    const id = ++last
    const timer = setTimeout(() => {
      waiting.delete(id)
      reject(new Error(`${method}: no answer in ${CALL_MS} ms`))
    }, CALL_MS)
    waiting.set(id, { method, timer, resolve, reject })
    socket.send(JSON.stringify({ id, method, params, sessionId }))
  })
  socket.onmessage = e => {
    const m = JSON.parse(e.data)
    if (m.id !== undefined) {
      const w = waiting.get(m.id)
      waiting.delete(m.id)
      if (!w) return
      clearTimeout(w.timer)
      if (m.error) w.reject(new Error(`${w.method}: ${m.error.message}`))
      else w.resolve(m.result)
    }
  }
  // Only what is looked into is attached to, once.
  const sessions = new Map()
  const attach = async targetId => {
    if (!sessions.has(targetId)) sessions.set(targetId, (await send('Target.attachToTarget', { targetId, flatten: true })).sessionId)
    return sessions.get(targetId)
  }
  // The window's page (type 'page') or the Webviews (type 'iframe') as they are now, each with its session.
  const targets = async (type, has = '') => {
    const { targetInfos } = await send('Target.getTargets')
    return Promise.all(targetInfos.filter(t => t.type === type && t.url.includes(has)).map(async t => ({ url: t.url, session: await attach(t.targetId) })))
  }
  // `expression` in the page of `session`: a value that JSON can carry.
  const evaluate = async (session, expression) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true }, session)
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text)
    return r.result.value
  }
  return { send, evaluate, targets, close: () => socket.close() }
}

import assert from 'node:assert/strict'
import { test } from 'node:test'
import plugin from '../server.ts'
import { sessionDirectory, wireV2Hooks } from '../src/server-v2.ts'
import { resolve } from 'node:path'
import { normalizeAction } from '../src/normalize.ts'
import { createCoordinator } from '../src/coordinator.ts'
import { createServerHooks } from '../src/server-hooks.ts'
import { createSaveCheckpoints } from '../src/save-checkpoint.ts'
import type { ContextBlock, ContextRequest } from '../src/protocol.ts'

test('v2 session location is already absolute, independent of the project-relative subpath', () => {
  const directory = resolve('repo', 'docs')
  assert.equal(sessionDirectory({ location: { directory }, subpath: 'docs' }), directory)
})

test('v2 hooks adapt a prompt and append context without overriding existing system parts', async () => {
  const handlers = new Map<string, (event: any) => Promise<void>>()
  const register = async (name: string, handler: (event: any) => Promise<void>) => { handlers.set(name, handler) }
  let received: unknown
  let action: ReturnType<typeof normalizeAction> = null
  let disposed = false
  const abort = await wireV2Hooks({
    location: { directory: '.', project: { directory: '.' } }, options: {}, mcp: { list: async () => ({ data: [] }) },
    session: { hook: register, get: async () => ({ id: 's', agent: 'build', model: { id: 'test', providerID: 'local' }, location: { directory: '.' } }) },
    tool: { hook: register },
    event: { subscribe: ({ signal }: { signal: AbortSignal }) => ({ async *[Symbol.asyncIterator]() {
      await new Promise<void>(resolve => signal.addEventListener('abort', () => resolve(), { once: true }))
    } }) },
  } as Parameters<typeof wireV2Hooks>[0], {
    'chat.message': async (input, output) => { received = [input, output.parts] },
    'experimental.chat.system.transform': async (_input, output) => { output.system.push('synthetic recall') },
    'tool.execute.before': async (input, output) => {
      action = normalizeAction(input.tool, output.args, { shell: null, cwd: '.', boundary: '.' })
    },
    dispose: async () => { disposed = true },
  })
  assert.equal(typeof plugin.server, 'function')
  assert.equal(typeof plugin.setup, 'function')
  await handlers.get('prompt')!({ sessionID: 's', messageID: 'm', prompt: { text: 'synthetic prompt' } })
  assert.deepEqual(received, [{ sessionID: 's', messageID: 'm', agent: 'build', model: { modelID: 'test', providerID: 'local' } }, [{ type: 'text', text: 'synthetic prompt' }]])
  const original = { type: 'text', text: 'keep', metadata: { origin: 'host' } }
  const output = { sessionID: 's', system: [original] }
  await handlers.get('context')!(output)
  assert.deepEqual(output.system, [original, { type: 'text', text: 'synthetic recall' }])
  const input = { prompt: 'Investigate synthetic behavior', description: 'Inspect fixture' }
  const event = { tool: 'subagent', sessionID: 's', id: 'call', input }
  await handlers.get('execute.before')!(event)
  assert.deepEqual(action, { tool: 'task', query: input.prompt })
  assert.equal(event.tool, 'subagent')
  assert.equal(event.input, input)
  await abort()
  assert.equal(disposed, true)
})

const user = (id: string) => ({ id, role: 'user', content: [{ type: 'text', text: `Question ${id}` }] })
const assistant = { role: 'assistant', content: [{ type: 'text', text: 'answer' }] }
const batch = [
  { role: 'assistant', content: [{ type: 'tool-call', id: 'a' }, { type: 'tool-call', id: 'b' }] },
  { role: 'tool', content: [{ type: 'tool-result', id: 'a', result: 'original' }] },
  { role: 'tool', content: [{ type: 'tool-result', id: 'b', result: 'error' }] },
]

test('v2 sends cross-project hints after the current message without provider settings or later replay', async () => {
  const h = await coordinatorHarness()
  try {
    const u1 = user('one')
    h.external('SIBLING_NOTE')
    await h.prompt('one')
    const first = await h.request([u1], 's', 'cloud')
    assert.doesNotMatch(JSON.stringify(first.system), /SIBLING_NOTE|ROUTE_ONE/)
    assert.match(JSON.stringify(first.messages.at(-1)), /SIBLING_NOTE/)
    await h.call('execute.before', { sessionID: 's', tool: 'bash', id: 'a', input: { command: 'git status' } })
    const second = await h.request([u1, ...batch])
    assert.deepEqual(second.messages.slice(0, first.messages.length), first.messages)
    assert.match(JSON.stringify(second.messages.at(-1)), /ACTION_ONE/)
    h.external('')
    await h.prompt('two')
    const next = await h.request([u1, ...batch, assistant, user('two')])
    assert.doesNotMatch(JSON.stringify(next), /SIBLING_NOTE/)
    assert.match(JSON.stringify(next.messages.at(-1)), /ROUTE_ONE/)
    assert.deepEqual(next.system, first.system)
  } finally { await h.stop() }
})

async function coordinatorHarness() {
  const handlers = new Map<string, (event: any) => Promise<void>>()
  const hook = async (name: string, handler: (event: any) => Promise<void>) => { handlers.set(name, handler) }
  let now = 0
  let cwd = '/synthetic'
  let revision = 1
  let workerDown = false
  let suffix = ''
  const caps = async () => ({ tools: revision === 1 ? ['bash'] : [], mcp: [], skills: [], revision })
  const settings = { cwd, ttlMs: 100, locationForSession: () => ({ cwd, scope: cwd }) }
  const b = (id: string, text: string, category: ContextBlock['category'], capabilityRevision?: number): ContextBlock =>
    ({ id, text, category, priority: 10, capabilityRevision })
  const coordinator = createCoordinator(settings, {
    async request(req: ContextRequest, _signal, baseline) {
      if (workerDown) throw new Error('synthetic worker failure')
      const blocks = req.operation === 'bootstrap' ? [b('boot', `BOOT ${cwd}`, 'bootstrap')]
        : req.operation === 'routes' && req.capabilityRevision === 1 && req.query?.startsWith('Question ')
          ? [b('route', 'ROUTE_ONE', 'route', 1)] : []
      const frame = { version: 1, kind: 'result', requestId: req.requestId, sessionId: req.sessionId, generation: req.generation,
        capabilityRevision: req.capabilityRevision, scope: req.scope ?? null, status: 'ok', blocks, diagnostics: [] } as const
      if (req.operation === 'recall' && suffix) {
        baseline?.({ ...frame, diagnostics: [] })
        return { ...frame, diagnostics: [], suffix }
      }
      return { ...frame, diagnostics: [] }
    }, async dispose() {},
  }, { now: () => now, waitUntil: () => new Promise(() => {}) }, caps, {
    async match() { return [] }, async matchDetailed(_command, _shell, _descriptors, rev) {
      return { status: 'ok', blocks: rev === 1 ? [b('action', 'ACTION_ONE', 'action_rule', 1)] : [] }
    }, async dispose() {}, diagnostics: [],
  })
  const adapter = createServerHooks({ coordinator, capabilities: caps, checkpoints: createSaveCheckpoints(),
    runtime: () => ({}), hostContext: () => ({ shell: 'bash', cwd, boundary: cwd }),
    resolveSessionLocation: async () => ({ cwd, scope: cwd }),
  }, settings)
  const stop = await wireV2Hooks({
    location: { directory: '.', project: { directory: '.' } }, options: {},
    mcp: { list: async () => ({ data: [] }) },
    session: { hook, get: async ({ sessionID }) => ({ id: sessionID, ...(sessionID === 'child' ? { parentID: 's' } : {}), location: { directory: cwd } }) },
    tool: { hook }, event: { async *subscribe() {} },
  }, adapter)
  const call = (name: string, event: unknown) => handlers.get(name)!(event)
  return {
    external: (text: string) => { suffix = text },
    stop, call, adapter, setRevision: (v: number) => { revision = v },
    move: (v: string) => { cwd = v }, expire: () => { now += 101 }, workerDown: () => { workerDown = true },
    async prompt(id: string, sessionID = 's') { await call('prompt', { sessionID, messageID: id, prompt: { text: `Question ${id}` } }) },
    async request(messages: unknown[], sessionID = 's', providerID = 'local') {
      const result = { sessionID, agent: 'build', model: { id: 'test', providerID }, system: [{ type: 'text', text: 'host' }], messages, tools: {} }
      await call('context', result)
      return result
    },
  }
}

test('v1 keeps delivering the matched prompt route through the system hook', async () => {
  const h = await coordinatorHarness()
  try {
    await h.adapter['chat.message']!({ sessionID: 'v1', messageID: 'native' }, {
      message: { id: 'native' } as never, parts: [{ type: 'text', text: 'Question v1' } as never],
    })
    const result = { system: ['host'] }
    await h.adapter['experimental.chat.system.transform']!({ sessionID: 'v1' } as never, result)
    assert.equal(result.system[0], 'host')
    assert.match(result.system[1]!, /ROUTE_ONE/)
  } finally { await h.stop() }
})

test('v2 automatically replays the real coordinator route and first post-tool action without rewriting host messages', async () => {
  const h = await coordinatorHarness()
  try {
    const u1 = user('one')
    await h.prompt('one')
    const first = await h.request([u1])
    assert.doesNotMatch(JSON.stringify(first.system), /ROUTE_ONE/)
    assert.match(JSON.stringify(first.messages.at(-1)), /ROUTE_ONE/)
    await h.call('execute.before', { sessionID: 's', tool: 'bash', id: 'a', input: { command: 'git status' } })
    const second = await h.request([u1, ...batch])
    assert.deepEqual(second.messages.slice(0, first.messages.length), first.messages)
    assert.deepEqual(second.messages.slice(first.messages.length, -1), batch)
    assert.match(JSON.stringify(second.messages.at(-1)), /ACTION_ONE/)
    assert.deepEqual(await h.request([u1, ...batch]), second)
    await h.prompt('two')
    h.setRevision(2)
    const third = await h.request([u1, ...batch, assistant, user('two')])
    assert.deepEqual(third.messages.slice(0, second.messages.length), second.messages)
    assert.match(JSON.stringify(third.messages.at(-1)), /No current guidance/)
    assert.deepEqual(third.system, first.system)
  } finally { await h.stop() }
})

test('v2 ignores provider names but guards same-anchor expiry, queued prompts and children', async () => {
  const h = await coordinatorHarness()
  try {
    const u1 = user('one')
    await h.prompt('one')
    const first = await h.request([u1])
    assert.equal(first.messages.length, 2)
    const other = await h.request([u1], 's', 'unknown')
    assert.deepEqual(other.messages, first.messages)
    assert.deepEqual(other.system, first.system)
    h.external('QUEUED_EXTERNAL')
    await h.prompt('two')
    const queued = await h.request([u1])
    assert.deepEqual(queued.messages, [u1])
    assert.doesNotMatch(JSON.stringify(queued), /ROUTE_ONE|QUEUED_EXTERNAL/)
    const unidentified = await h.request([{ ...u1, id: undefined }])
    assert.doesNotMatch(JSON.stringify(unidentified), /ROUTE_ONE|QUEUED_EXTERNAL/)
    const u2 = user('two')
    const current = await h.request([u1, assistant, u2])
    assert.match(JSON.stringify(current.messages.at(-1)), /ROUTE_ONE/)
    assert.match(JSON.stringify(current.messages.at(-1)), /QUEUED_EXTERNAL/)
    h.expire()
    h.workerDown()
    const expired = await h.request([u1, assistant, u2])
    assert.deepEqual(expired.messages, [u1, assistant, u2])
    assert.doesNotMatch(JSON.stringify(expired.system), /ROUTE_ONE/)
    await h.prompt('one', 'child')
    assert.deepEqual((await h.request([u1], 'child')).messages, [u1])
  } finally { await h.stop() }
})

test('v2 retires projected data on history rewrite, compaction and scope change', async () => {
  const h = await coordinatorHarness()
  try {
    const u1 = user('one')
    await h.prompt('one')
    assert.equal((await h.request([u1])).messages.length, 2)
    const rewritten = { ...u1, content: [{ type: 'text', text: 'edited' }] }
    assert.deepEqual((await h.request([rewritten])).messages, [rewritten])
    await h.call('compaction', { sessionID: 's', system: [], messages: [u1] })
    await h.prompt('two')
    const u2 = user('two')
    const compacted = await h.request([u2])
    assert.equal(compacted.messages.length, 2)
    assert.doesNotMatch(JSON.stringify(compacted.messages), /Question one/)
    h.move('/other')
    const moved = await h.request([u2])
    assert.deepEqual(moved.messages, [u2])
    assert.doesNotMatch(JSON.stringify(moved.system), /BOOT \/synthetic/)
  } finally { await h.stop() }
})

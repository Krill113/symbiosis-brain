import assert from 'node:assert/strict'
import { test } from 'node:test'
import plugin, { createServerPlugin } from '../server.ts'
import { portableMcpCommand } from '../install/cli.ts'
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

test('runtime fallback reads a nested local command, never evaluates its environment', async () => {
  const python = resolve('synthetic', 'python.exe'), vault = resolve('synthetic', 'vault')
  let captured: { pythonExe: string; vault: string; env?: unknown } | undefined
  const create = createServerPlugin({ workerPool(settings) {
    captured = settings
    return { async request(request) { return { ...request, kind: 'result', status: 'degraded', scope: null, blocks: [], diagnostics: [] } }, async dispose() {} }
  } })
  const mcp = { type: 'local', command: portableMcpCommand(python, vault), environment: { FIXTURE_ONLY: 'not-for-worker' } }
  const launch = async (value: object) => create({ directory: process.cwd(), client: {
    config: { async get() { return { data: { mcp: { servers: { 'symbiosis-brain': value } } } } } },
  } } as never, {} as never)
  const hooks = await launch(mcp)
  assert.equal(captured?.pythonExe, python)
  assert.equal(captured?.vault, vault)
  assert.equal(captured?.env, undefined)
  await hooks.dispose?.()
  for (const override of [{ disabled: true }, { environment: { PYTHONPATH: 'not-for-worker' } }]) {
    captured = undefined
    const blocked = await launch({ ...mcp, ...override })
    assert.equal(captured, undefined)
    await blocked.dispose?.()
  }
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
    assert.match(JSON.stringify(next.messages), /ROUTE_ONE/)
    assert.match(JSON.stringify(next.messages[1]), /ROUTE_ONE/)
    assert.match(JSON.stringify(next.messages[5]), /ACTION_ONE/)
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
  let memory = ''
  const caps = async () => ({ tools: revision === 1 ? ['bash'] : [], mcp: [], skills: [], revision })
  const settings = { cwd, locationForSession: () => ({ cwd, scope: cwd }) }
  const b = (id: string, text: string, category: ContextBlock['category'], capabilityRevision?: number): ContextBlock =>
    ({ id, text, category, priority: 10, capabilityRevision })
  const coordinator = createCoordinator(settings, {
    async request(req: ContextRequest, _signal, baseline) {
      if (workerDown) throw new Error('synthetic worker failure')
      const blocks = req.operation === 'bootstrap' ? [b('boot', `BOOT ${cwd}`, 'bootstrap')]
        : req.operation === 'recall' && memory ? [b(memory.split(' ')[0]!, memory, 'memory')]
        : req.operation === 'routes' && req.capabilityRevision === 1 && req.query?.startsWith('Question ')
          ? [b('route', req.query.startsWith('Question change') ? `ROUTE_ONE ${req.query}` : 'ROUTE_ONE', 'route', 1)] : []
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
    note: (text: string) => { memory = text }, advance: (ms: number) => { now += ms },
    stop, call, adapter, setRevision: (v: number) => { revision = v },
    move: (v: string) => { cwd = v }, workerDown: () => { workerDown = true },
    async prompt(id: string, sessionID = 's') { await call('prompt', { sessionID, messageID: id, prompt: { text: `Question ${id}` } }) },
    async request(messages: unknown[], sessionID = 's', providerID = 'local') {
      const result = { sessionID, agent: 'build', model: { id: 'test', providerID }, system: [{ type: 'text', text: 'host' }], messages, tools: {} }
      await call('context', result)
      return result
    },
  }
}

for (const version of ['v1', 'v2']) {
  test(`${version}: a pause alone cannot withdraw advice or change an unchanged request`, async () => {
    const h = await coordinatorHarness()
    try {
      h.external('SAME_TURN_EXTERNAL')
      h.note('LOCAL_MEMORY')
      if (version === 'v2') await h.prompt('one')
      else await h.adapter['chat.message']!({ sessionID: 's', messageID: 'one' }, {
        message: { id: 'one' } as never, parts: [{ type: 'text', text: 'Question one' } as never],
      })
      await h.call('execute.before', { sessionID: 's', tool: 'bash', id: 'a', input: { command: 'git status' } })
      const history = [user('one'), ...batch]
      const request = async () => {
        if (version === 'v2') return h.request([...history])
        const result = { system: ['host'] }
        await h.adapter['experimental.chat.system.transform']!({ sessionID: 's' } as never, result)
        return result
      }
      const first = await request()
      for (const marker of ['BOOT', 'ROUTE_ONE', 'ACTION_ONE', 'LOCAL_MEMORY', 'SAME_TURN_EXTERNAL']) {
        assert.ok(JSON.stringify(first).includes(marker), marker)
      }
      for (const delta of [1_800_001, 5_400_000]) {
        h.advance(delta)
        assert.deepEqual(await request(), first)
      }
      if (version === 'v2') {
        const continued = await h.request([...history, ...batch])
        assert.deepEqual(continued.messages, [...(first as typeof continued).messages, ...batch])
        assert.doesNotMatch(JSON.stringify(continued), /No current guidance/)
      }
    } finally { await h.stop() }
  })
}

test('v2 keeps the prefix across 30 minutes and delivers new guidance only at the tail', async () => {
  const h = await coordinatorHarness()
  try {
    const one = user('one')
    await h.prompt('one')
    const first = await h.request([one])
    h.advance(1_800_001)
    await h.call('execute.before', { sessionID: 's', tool: 'bash', id: 'a', input: { command: 'git status' } })
    const after = await h.request([one, ...batch])
    assert.deepEqual(after.system, first.system)
    assert.deepEqual(after.messages.slice(0, -1), [...first.messages, ...batch])
    assert.match(JSON.stringify(after.messages.at(-1)), /ACTION_ONE/)
    assert.deepEqual(await h.request([one, ...batch]), after)
  } finally { await h.stop() }
})

test('v2 keeps earlier hints after 16 changes without falling back to system', async () => {
  const h = await coordinatorHarness()
  try {
    const history: unknown[] = []
    let prefix: unknown[] = []
    for (let n = 0; n < 20; n++) {
      const id = `change${n}`
      await h.prompt(id)
      history.push(user(id))
      const result = await h.request([...history])
      assert.doesNotMatch(JSON.stringify(result.system), /ROUTE_ONE/)
      assert.deepEqual(result.messages.slice(0, prefix.length), prefix)
      assert.match(JSON.stringify(result.messages.at(-1)), new RegExp(`ROUTE_ONE Question ${id}`))
      prefix = result.messages
      history.push(assistant)
    }
  } finally { await h.stop() }
})

test('v2 never redirects a hint into system on an unsafe tool boundary', async () => {
  const h = await coordinatorHarness()
  try {
    await h.prompt('one')
    const messages = [user('one'), batch[0]]
    const request = await h.request(messages)
    assert.equal(cues(request), 1)
    assert.deepEqual(request.messages.at(-1), batch[0])
    assert.doesNotMatch(JSON.stringify(request.system), /ROUTE_ONE/)
    assert.match(JSON.stringify((await h.request([user('one'), ...batch])).messages.at(-1)), /ROUTE_ONE/)
  } finally { await h.stop() }
})

test('v2 suppresses repeated notes for 30 minutes per prompt path and 2 minutes per action path', async () => {
  const h = await coordinatorHarness()
  const history: unknown[] = []
  const turn = async (id: string, action: boolean) => {
    h.note(action ? '' : 'SAME_NOTE')
    await h.prompt(id)
    history.push(user(id))
    if (action) {
      h.note('SAME_NOTE')
      await h.call('execute.before', { sessionID: 's', tool: 'edit', id, input: { filePath: '/synthetic/main.ts', newString: 'synthetic change' } })
      history.push(...batch)
    }
    const result = await h.request([...history])
    history.push(assistant)
    return JSON.stringify(result.messages.at(-1))
  }
  try {
    assert.match(await turn('change1', false), /SAME_NOTE/)
    assert.match(await turn('change2', true), /SAME_NOTE/)
    h.advance(119_999)
    assert.doesNotMatch(await turn('change3', true), /SAME_NOTE/)
    h.advance(1)
    assert.match(await turn('change4', true), /SAME_NOTE/)
    assert.doesNotMatch(await turn('change5', false), /SAME_NOTE/)
    h.advance(1_680_000)
    assert.match(await turn('change6', false), /SAME_NOTE/)
  } finally { await h.stop() }
})

const cue = 'Memory: brain_search, brain_read, brain_lint.'
const cues = (value: unknown) => JSON.stringify(value).split(cue).length - 1

test('v2 cues genuine admitted prompts even without recall; no extra cues for tools, synthetic input or retries', async () => {
  const h = await coordinatorHarness()
  try {
    h.workerDown()
    const one = user('one')
    const original = structuredClone(one)
    await h.prompt('one')
    const first = await h.request([one])
    assert.equal(cues(first.messages), 1)
    assert.equal(cues(first.system), 0)
    assert.deepEqual(one, original)
    await h.prompt('one')
    assert.deepEqual(await h.request([one]), first)
    const after = await h.request([one, ...batch])
    assert.deepEqual(after.messages.slice(0, first.messages.length), first.messages)
    assert.equal(cues(after), 1)
    assert.equal(cues(await h.request([one, ...batch, user('synthetic')])), 1)
    await h.prompt('two')
    await h.prompt('three')
    assert.equal(cues(await h.request([one, assistant, user('two')])), 2)
    assert.equal(cues(await h.request([one, assistant, user('two'), assistant, user('three')])), 3)
    await h.prompt('child', 'child')
    assert.equal(cues(await h.request([user('child')], 'child')), 0)
  } finally { await h.stop() }
})

test('v2 replays history on an unidentified helper and starts fresh for a new prompt after a rewrite', async () => {
  const h = await coordinatorHarness()
  try {
    await h.prompt('change1')
    const one = user('change1')
    const first = await h.request([one])
    const anon = { role: 'user', content: [{ type: 'text', text: 'notification' }] }
    const helper = await h.request([one, assistant, anon])
    assert.deepEqual(helper.system, first.system)
    assert.deepEqual(helper.messages.slice(0, first.messages.length), first.messages)
    assert.equal(cues(helper), 1)
    await h.prompt('change2')
    const rewritten = await h.request([user('change2')])
    assert.match(JSON.stringify(rewritten.messages.at(-1)), /ROUTE_ONE Question change2/)
    assert.doesNotMatch(JSON.stringify(rewritten), /change1/)
  } finally { await h.stop() }
})

test('recognized service notifications do not receive a user cue in either adapter', async () => {
  const h = await coordinatorHarness()
  try {
    for (const [i, text] of ['[SYSTEM NOTIFICATION - NOT USER INPUT]', ' <task-notification>done', '<cross-session-message from="test">hello'].entries()) {
      const id = `notice${i}`
      await h.call('prompt', { sessionID: 's', messageID: id, prompt: { text } })
      assert.equal(cues(await h.request([{ id, role: 'user', content: [{ type: 'text', text }] }])), 0)
      const info = { id, role: 'user', sessionID: 'v1' }
      const parts = [{ type: 'text', text }]
      await h.adapter['chat.message']!({ sessionID: 'v1', messageID: id }, { message: info as never, parts: parts as never })
      const out = { messages: [{ info, parts }] }
      await h.adapter['experimental.chat.messages.transform']!({}, out as never)
      assert.equal(cues(out), 0)
    }
  } finally { await h.stop() }
})

for (const kind of ['media', 'long text']) {
  test(`v2 delivers after historical ${kind} and rejects stale replay if it changes`, async () => {
    const h = await coordinatorHarness()
    try {
      const history = (value: string) => ({ id: 'old', role: 'user', content: [kind === 'media'
        ? { type: 'media', mime: 'image/png', source: { type: 'bytes', data: new Uint8Array([0, value.charCodeAt(0)]) } }
        : { type: 'text', text: 'a'.repeat(1_000_001) + value }] })
      const old = history('A')
      if (kind === 'media') {
        await h.prompt('old')
        assert.doesNotMatch(JSON.stringify(await h.request([old])), /ROUTE_ONE/)
      }
      await h.prompt('change2')
      const input = [old, assistant, user('change2')]
      const original = structuredClone(input)
      const first = await h.request(input)
      assert.match(JSON.stringify(first.messages.at(-1)), /ROUTE_ONE Question change2/)
      assert.deepEqual(input, original)
      assert.deepEqual(await h.request(input), first)
      const next = await h.request([...input, ...batch])
      assert.deepEqual(next.messages.slice(0, first.messages.length), first.messages)
      const changed = await h.request([history('B'), ...input.slice(1), ...batch])
      assert.doesNotMatch(JSON.stringify(changed), /ROUTE_ONE/)
    } finally { await h.stop() }
  })
}

test('v2 compaction does not consume queued guidance or send it to the summary', async () => {
  const h = await coordinatorHarness()
  try {
    await h.prompt('one')
    const first = await h.request([user('one')])
    assert.deepEqual((await h.request([user('one'), batch[0]])).messages.slice(0, first.messages.length), first.messages)
    h.external('SIBLING_PENDING')
    await h.prompt('two')
    assert.deepEqual((await h.request([user('one')])).messages, first.messages)
    const compact = { sessionID: 's', system: [], messages: [user('one')] }
    await h.call('compaction', compact)
    assert.doesNotMatch(JSON.stringify(compact), /SIBLING_PENDING|ROUTE_ONE|brain_lint/)
    const next = await h.request([user('two')])
    assert.match(JSON.stringify(next.messages), /SIBLING_PENDING/)
    assert.equal(cues(next), 1)
  } finally { await h.stop() }
})

test('v2 remembers both delivery channels for a note matched twice on one turn', async () => {
  const h = await coordinatorHarness()
  try {
    const edit = (id: string) => h.call('execute.before', { sessionID: 's', tool: 'edit', id, input: { filePath: '/synthetic/main.ts', newString: 'synthetic change' } })
    h.note('SAME_NOTE')
    await h.prompt('change1')
    const first = await h.request([user('change1')])
    assert.match(JSON.stringify(first.messages.at(-1)), /SAME_NOTE/)
    await edit('edit1')
    await h.call('execute.before', { sessionID: 's', tool: 'bash', id: 'shell', input: { command: 'git status' } })
    const second = await h.request([user('change1'), ...batch])
    assert.match(JSON.stringify(second.messages.at(-1)), /SAME_NOTE/)
    h.note('')
    await h.prompt('change2')
    h.note('SAME_NOTE')
    await edit('edit2')
    const third = await h.request([user('change1'), ...batch, assistant, user('change2'), ...batch])
    assert.doesNotMatch(JSON.stringify(third.messages.at(-1)), /SAME_NOTE/)
  } finally { await h.stop() }
})

test('v2 delivers fresh large hints beyond 16k and resumes after compaction', async () => {
  const h = await coordinatorHarness()
  try {
    const history: unknown[] = []
    let prefix: unknown[] = []
    for (let n = 0; n < 8; n++) {
      const id = `large${n}`
      h.note(`${id} ${'a'.repeat(3300)}`)
      await h.prompt(id)
      history.push(user(id))
      const result = await h.request([...history])
      assert.deepEqual(result.messages.slice(0, prefix.length), prefix)
      assert.doesNotMatch(JSON.stringify(result.system), /ROUTE_ONE|Relevant experience/)
      assert.match(JSON.stringify(result.messages.at(-1)), new RegExp(`${id} aaa`))
      prefix = result.messages
      history.push(assistant)
    }
    assert.equal(cues(prefix), 8)
    await h.call('compaction', { sessionID: 's', system: [], messages: history })
    h.note('AFTER_COMPACTION')
    await h.prompt('compact')
    assert.match(JSON.stringify((await h.request([user('compact')])).messages.at(-1)), /AFTER_COMPACTION/)
  } finally { await h.stop() }
})

test('v1 cues only actual root input on the request copy, not synthetic messages', async () => {
  const h = await coordinatorHarness()
  try {
    const sessionID = 'v1'
    const make = (id: string, synthetic: boolean) => ({ info: { sessionID, id, role: 'user' }, parts: [{ type: 'text', text: 'Question', synthetic }] })
    const messages = [make('real', false), make('notification', true), make('unknown', false)]
    for (const { info, parts } of messages.slice(0, 2)) {
      await h.adapter['chat.message']!({ sessionID, messageID: info.id }, { message: info as never, parts: parts as never })
    }
    const hostMessages = [...messages]
    const output = { messages: hostMessages }
    await h.adapter['experimental.chat.messages.transform']!({}, output as never)
    await h.adapter['experimental.chat.messages.transform']!({}, output as never)
    assert.equal(cues(hostMessages), 1) // v1 consumes the original array, not output.messages
    assert.equal(cues(messages), 0)
    assert.equal(cues(output.messages[0]), 1)
    assert.equal(cues(output.messages.slice(1)), 0)
  } finally { await h.stop() }
})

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

test('v2 ignores provider names but guards turn boundaries, queued prompts and children', async () => {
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
    assert.deepEqual(queued.messages, first.messages)
    assert.doesNotMatch(JSON.stringify(queued), /QUEUED_EXTERNAL/)
    const unidentified = await h.request([{ ...u1, id: undefined }])
    assert.doesNotMatch(JSON.stringify(unidentified), /ROUTE_ONE|QUEUED_EXTERNAL/)
    const u2 = user('two')
    const current = await h.request([u1, assistant, u2])
    assert.match(JSON.stringify(current.messages.at(-1)), /ROUTE_ONE/)
    assert.match(JSON.stringify(current.messages.at(-1)), /QUEUED_EXTERNAL/)
    h.advance(7_200_001)
    h.workerDown()
    await h.request([])
    assert.deepEqual(await h.request([u1, assistant, u2]), current)
    await h.prompt('three')
    const next = await h.request([u1, assistant, u2, assistant, user('three')])
    assert.doesNotMatch(JSON.stringify(next), /QUEUED_EXTERNAL/)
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
    const edited = await h.request([rewritten])
    assert.doesNotMatch(JSON.stringify(edited), /ROUTE_ONE/)
    assert.match(JSON.stringify(edited), /edited/)
    await h.call('compaction', { sessionID: 's', system: [], messages: [u1] })
    await h.prompt('two')
    const u2 = user('two')
    const compacted = await h.request([u2])
    assert.equal(compacted.messages.length, 2)
    assert.doesNotMatch(JSON.stringify(compacted.messages), /Question one/)
    h.move('/other')
    const moved = await h.request([u2])
    assert.doesNotMatch(JSON.stringify(moved.messages), /ROUTE_ONE/)
    assert.doesNotMatch(JSON.stringify(moved.system), /BOOT \/synthetic/)
  } finally { await h.stop() }
})

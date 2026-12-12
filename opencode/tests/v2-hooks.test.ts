import assert from 'node:assert/strict'
import { test } from 'node:test'
import plugin from '../server.ts'
import { sessionDirectory, wireV2Hooks } from '../src/server-v2.ts'
import { resolve } from 'node:path'
import { normalizeAction } from '../src/normalize.ts'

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

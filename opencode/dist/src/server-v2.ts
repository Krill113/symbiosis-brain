import type { Hooks } from '@opencode-ai/plugin'

// The Promise plugin API of OpenCode 2.5.1; only the fields used here.
type Register<Events> = <K extends keyof Events>(name: K, callback: (event: Events[K]) => Promise<void>) => Promise<void>
type Model = { id: string; providerID: string }
type Session = { id: string; agent?: string; model?: Model; parentID?: string; location: { directory: string }; subpath?: string }
type System = { type: 'text'; text: string }
type Request = { sessionID: string; agent: string; model: Model; system: System[]; tools: Record<string, unknown> }
type Tool = { sessionID: string; id: string; tool: string; input: unknown }
type Result = { output?: unknown; content?: string | ReadonlyArray<unknown>; metadata?: unknown }
type Event = { type: string; data?: Record<string, unknown> }
export type V2Context = {
  location: { directory: string; project: { directory: string } }
  options: Record<string, unknown>
  session: { get(input: { sessionID: string }): Promise<Session>; hook: Register<{
    prompt: { sessionID: string; messageID: string; prompt: { text: string } }
    context: Request
    compaction: Request
  }> }
  tool: { hook: Register<{ 'execute.before': Tool; 'execute.after': Tool & ({ status: 'completed'; result: Result } | { status: 'error' }) }> }
  mcp: { list(): Promise<{ data: ReadonlyArray<{ name: string; status: { status: string } }> }> }
  event: { subscribe(options: { signal: AbortSignal }): AsyncIterable<Event> }
}

type AdapterHooks = Hooks & { dispose?: () => Promise<void> }
export const sessionDirectory = (session: Pick<Session, 'location' | 'subpath'>) => session.location.directory
const modelSelection = (model: Model) => ({ modelID: model.id, providerID: model.providerID })

export async function wireV2Hooks(ctx: V2Context, hooks: AdapterHooks, onTools: (request: Request) => Promise<void> = async () => {}) {
  const controller = new AbortController()
  let events: Promise<void> | undefined
  const cleanup = async () => {
    controller.abort()
    await events
    await hooks.dispose?.()
  }
  try {
    // v2's shell hook offers neither target locality nor session identity. It
    // must not receive the local Python and vault paths for a remote shell.
    await ctx.session.hook('prompt', async ({ sessionID, messageID, prompt }) => {
      const session = await ctx.session.get({ sessionID }).catch(() => undefined)
      await hooks['chat.message']?.({ sessionID, messageID, agent: session?.agent,
        model: session?.model && modelSelection(session.model) }, {
        message: { id: messageID } as never, parts: [{ type: 'text', text: prompt.text } as never],
      })
    })
    await ctx.session.hook('context', async (request) => {
      await onTools(request)
      const { sessionID } = request
      const output = { system: request.system.map(part => part.text) }
      const count = output.system.length
      await hooks['experimental.chat.system.transform']?.({ sessionID } as never, output)
      request.system.push(...output.system.slice(count).map(text => ({ type: 'text' as const, text })))
    })
    await ctx.session.hook('compaction', async (request) => {
      const output = { context: request.system.map(part => part.text) }
      const count = output.context.length
      await hooks['experimental.session.compacting']?.({ sessionID: request.sessionID }, output)
      request.system.push(...output.context.slice(count).map(text => ({ type: 'text' as const, text })))
    })
    const toolInput = (event: Tool) => ({ tool: event.tool, sessionID: event.sessionID, callID: event.id })
    await ctx.tool.hook('execute.before', async (event) => {
      const output = { args: event.input }
      const observation = toolInput(event)
      if (observation.tool === 'subagent') observation.tool = 'task'
      await hooks['tool.execute.before']?.(observation, output)
      if (output.args !== event.input) event.input = output.args
    })
    await ctx.tool.hook('execute.after', async (event) => {
      if (event.status === 'error') return
      const original = event.result.content
      const output = { ...event.result, output: typeof original === 'string' ? original : event.result.output } as never
      await hooks['tool.execute.after']?.({ ...toolInput(event), args: event.input }, output)
      if (typeof original === 'string') event.result = { ...event.result, content: (output as { output: string }).output }
      else if (typeof event.result.output === 'string' && !original) event.result = output
    })
    events = (async () => {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        if (controller.signal.aborted) break
        const data = event.data
        const id = data?.sessionID
        if (typeof id !== 'string') continue
        let type = event.type
        let properties: Record<string, unknown> = data!
        if (type === 'session.created' || type === 'session.moved') {
          const session = await ctx.session.get({ sessionID: id }).catch(() => undefined)
          if (!session || controller.signal.aborted) continue
          properties = { info: { id, parentID: session.parentID, directory: sessionDirectory(session) } }
          if (type === 'session.moved') type = 'session.updated'
        } else if (type === 'session.compaction.ended') type = 'session.compacted'
        else if (type !== 'session.deleted') continue
        await hooks.event?.({ event: { type, properties } as never })
      }
    })().catch(() => { if (!controller.signal.aborted) console.warn('[symbiosis-brain] adapter_event_stream_unavailable') })
    return cleanup
  } catch (error) {
    await cleanup()
    throw error
  }
}

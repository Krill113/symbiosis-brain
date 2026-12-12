/** @jsxImportSource @opentui/solid */
import type { TuiPlugin, TuiPluginModule } from '@opencode-ai/plugin/tui';
import { useTerminalDimensions } from '@opentui/solid';
import { createStatusView } from './src/host-ui.ts';
import { projectStatus, readStatusInput } from './src/status-view.ts';

function StatusLine(props: { api: Parameters<TuiPlugin>[0] }) {
  const dimensions = useTerminalDimensions();
  const diagnostics = (globalThis as typeof globalThis & {
    process?: { env?: Record<string, string | undefined> };
  }).process?.env?.TASK8_TUI_DIAGNOSTICS === '1';
  const view = createStatusView(props.api, () => Math.max(0, dimensions().width - (diagnostics ? 7 : 0)));
  return <text fg={props.api.theme.current.textMuted}>{(() => {
    const size = dimensions();
    const text = view().text;
    return diagnostics ? `D${size.width}x${size.height} ${text}` : text;
  })()}</text>;
}

const tui: TuiPlugin = async (api) => {
  // Slot registration is owned by the host plugin lifecycle; the returned string
  // is an ID, not an unregister callback.
  api.slots.register({
    slots: {
      app_bottom: () => <StatusLine api={api} />,
    },
  });
};

// OpenCode 2.5.1 exposes reactive session data through the slot context.
type V2Tui = {
  theme: { text: { muted: Parameters<typeof StatusText>[0]['color'] } };
  renderer: { width: number };
  ui: { slot(claim: { append: 'home.footer' | 'prompt.footer.status'; render(input: { sessionID?: string }): ReturnType<typeof StatusText> }): () => void };
  data: {
    session: { message: { list(id: string): Array<{ id: string; type: string; model?: { id: string; providerID: string; variant?: string }; tokens?: { input: number; output: number; reasoning: number; cache: { read: number; write: number } } }> } };
    location: {
      model: { list(): Array<{ modelID: string; providerID: string; limit?: { context?: number } }> | undefined };
      mcp: { server: { list(): Array<{ status: { status: string } }> | undefined } };
    };
  };
};

function StatusText(props: { color: Parameters<typeof import('@opentui/core').RGBA.fromHex>[0] | import('@opentui/core').RGBA; text: () => string }) {
  return <text fg={props.color}>{props.text()}</text>;
}

function V2StatusLine(props: { ctx: V2Tui; sessionID?: string }) {
  const dimensions = useTerminalDimensions();
  const { ctx } = props;
  const text = () => {
    const models = ctx.data.location.model.list() ?? [];
    const input = readStatusInput({ renderer: ctx.renderer, state: {
      ready: true,
      session: { messages: id => ctx.data.session.message.list(id).flatMap(message => message.type === 'assistant'
        ? [{ id: message.id, role: 'assistant', providerID: message.model?.providerID, modelID: message.model?.id,
          variant: message.model?.variant, tokens: message.tokens }]
        : message.type === 'compaction' ? [{ id: message.id, role: 'user' }] : []) },
      part: () => [{ type: 'compaction' }],
      provider: models.map(model => model.providerID).filter((id, index, list) => list.indexOf(id) === index)
        .map(id => ({ id, models: Object.fromEntries(models.filter(model => model.providerID === id).map(model => [model.modelID, model])) })),
      mcp: () => {
        const servers = ctx.data.location.mcp.server.list();
        if (!servers) throw new Error('mcp_not_synced');
        return servers.map(server => server.status);
      },
    } }, props.sessionID, dimensions().width);
    return projectStatus(input).text;
  };
  return <StatusText color={ctx.theme.text.muted} text={text} />;
}

function setup(ctx: V2Tui) {
  const home = ctx.ui.slot({ append: 'home.footer', render: () => <V2StatusLine ctx={ctx} /> });
  const session = ctx.ui.slot({ append: 'prompt.footer.status', render: input => <V2StatusLine ctx={ctx} sessionID={input.sessionID} /> });
  return () => { session(); home(); };
}

const plugin: TuiPluginModule & { id: string; setup: typeof setup } = {
  id: 'symbiosis-brain-status-tui',
  tui,
  setup,
};

export default plugin;

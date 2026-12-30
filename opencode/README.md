# Symbiosis Brain for OpenCode

The OpenCode adapter adds scoped project bootstrap, hybrid memory recall and
tool guidance to normal OpenCode sessions. It uses the same vault, search
algorithm and canonical skills as the other Brain clients. Claude Code does
not need to be installed.

## Requirements

- Windows for automatic setup, repair and removal. The protected configuration
  commit helper fails closed on other platforms; automatic installation there
  is not supported by this version.
- Python 3.12+ with the supported Brain dependencies; `uv` can manage Python.
- Node.js 22.6+ on PATH, or provide `--node PATH` to each management command.
- The adapter supports the OpenCode v1 and v2 plugin formats. It registers one
  plugin directory; you do not need to choose a model, pin a client version or
  edit the plugin paths by hand. See [installed-host checks](acceptance/installed-host.md)
  for the versions and scenarios exercised.
- A usable Brain vault/index. The embedding model is downloaded on first use
  unless already cached. OpenCode may separately install its own pinned plugin
  dependencies on first startup; allow that normal host bootstrap or prepare its
  cache. An offline Brain wheel does not make a fresh OpenCode profile offline.
- `grep -E` for compiled shell-action rules. If unavailable, those rules report
  degraded availability rather than executing shell text or replacing ERE with
  a different regex engine.

## Install

On macOS, use [manual setup](#macos-manual-setup) instead. On Windows, run these commands in PowerShell. Choose your own permanent vault path:

```powershell
uv tool install symbiosis-brain
symbiosis-brain init-vault --vault "$HOME/symbiosis-brain-vault"
symbiosis-brain setup opencode --vault "$HOME/symbiosis-brain-vault"
symbiosis-brain doctor opencode
```

If you have a reviewed wheel instead, pass its actual file path to
`uv tool install` in place of `symbiosis-brain`.

**Quit and restart OpenCode.** Plugins and commands are loaded at startup.
Review the host's native permission/trust prompts normally; the adapter does not
grant tool permissions or replace provider credentials. Connect your preferred
provider through OpenCode. There is no fixed model/provider in Brain commands.

For an explicit configuration directory or Node executable:

```powershell
symbiosis-brain setup opencode --vault "$HOME/symbiosis-brain-vault" --config-dir "./test-opencode-config" --node "C:/Program Files/nodejs/node.exe"
symbiosis-brain doctor opencode --config-dir "./test-opencode-config" --node "C:/Program Files/nodejs/node.exe"
```

The installer respects the active OpenCode configuration directory. An explicit
`OPENCODE_CONFIG` must select `opencode.json` or `opencode.jsonc`; unsupported
filenames and ambiguous lower-precedence selections fail with a diagnostic.
The usual default is `$XDG_CONFIG_HOME/opencode`, or `~/.config/opencode`.

Setup registers one server module in `opencode.json[c]`, a separate TUI module
in `tui.json`, packaged skills through `skills.paths`, and three command files.
For field checks in development builds, keep `brain-save` in that packaged skills
root with its `reminders/` resources and allow access to the registered vault.
A standalone MCP connection does not provide field checks.
The Python interpreter, package, vault and MCP command come from the actual
installation. The vault and package are not deleted on removal. Existing MCP
registration must match the intended vault/runtime or be receipt-owned and
eligible for upgrade; a different registration is a conflict.

Unrelated configuration, Orca plugins and `/commands` are preserved. Legacy
recall copies or conflicting skill/command names require explicit resolution;
setup does not silently delete changed user files or disable unrelated skills.
Do not run two active recall implementations in the same project.

## macOS manual setup

For OpenCode 2, the example includes memory tools, skills and an **optional experimental plugin** for automatic hints. The installer does not change your Mac profile, install a TUI or register commands. You can use memory tools without the plugin.

In a [field check on Apple Silicon](acceptance/installed-host.md#macos-prompt-hints), OpenCode Desktop 2.6.7 included Brain hints in the first ordinary model request after restart. The check did not cover action hints or compare fresh chats with the plugin on and off.

Quit OpenCode before editing the profile. A live edit can restart Brain immediately, and each open folder can start its own server. If you’re upgrading, [finish the index migration](../docs/updating-brain.md#search-and-restart) before reopening multiple folders.

With `uv` available, for a **new** installation run:

```sh
uv tool install symbiosis-brain
symbiosis-brain init-vault --vault "$HOME/symbiosis-brain-vault"
symbiosis-brain setup opencode --vault "$HOME/symbiosis-brain-vault"
```

Already connected manually? [Update the package first](../docs/updating-brain.md#manual-opencode-on-macos). Run just the last command with the actual vault to print the example. Exit code 2 **with a fragment** means nothing was installed automatically. If there is no fragment, resolve the error first. Never copy a Python binary or redirect this output over your configuration.

1. Back up the active `opencode.json` or `opencode.jsonc`. With permission, add only missing entries. For a new OpenCode 2 profile use `mcp.servers.symbiosis-brain` and append the packaged skills path once to `skills`. Keep existing working registrations (including flat `mcp` and `skills.paths`), comments, environment and timeouts. Stop if the interpreter or vault differs.
2. To try automatic hints, append the **single entry** in `plugins` to the active user profile. This loads local code and can send relevant note excerpts to your configured model. Only use the directory from your trusted installation. If Brain already appears in `plugin`, `plugins` or an auto-loaded plugin directory, do not add another copy. This is not a managed installation and does not grant automatic cross-project access.
3. Fully restart OpenCode. Check `brain_status` for the expected vault, version and index, then check an ordinary question as described below. `doctor opencode` checks managed records, not this manual connection. To undo the change, remove only the entries you added and restart.

## Verify and use

1. `doctor opencode` reports an installed adapter with no conflicts.
2. OpenCode's slash menu contains `/brain-init`, `/brain-save`, `/brain-sync`.
3. `/brain-init` invokes the canonical bootstrap/onboarding skill. For a new
   project, follow its onboarding steps; a v1 scope marker in `CLAUDE.md` keeps
   project identity stable across clients.
4. `/brain-save` invokes the canonical retrospective and deduplicated saving
   workflow. Writes happen through Brain tools, not by copying the transcript.
5. `/brain-sync` explicitly explains that **vault Git sync is deferred**. It does
   not run Git or claim a sync. If you separately request index refresh, the
   agent may invoke MCP `brain_sync`.
6. The footer shows model/effort, last working-request context usage and MCP
   connectivity. Before a working response, unknown fields are `?`; last-used
   values are labeled rather than presented as a current selection.

To check automatic recall after a restart, use the same project in a fresh session. Ask about a distinctive, non-sensitive detail already in its Brain notes without including the answer or asking for a search. Check that the matching note reached the **normal request** as a Brain hint, not through a manual tool call. A visible popup is not required. A healthy MCP connection or a plausible answer alone does not prove that the hooks ran. If the client doesn't expose that evidence, report what you could verify instead.

Automatic recall observes prompts and relevant actions and appends a bounded
reference snapshot to the next applicable model request. It does not throw a
tool error, change tool arguments or ask you to repeat the tool. Recommendations
are filtered by actual available capabilities. Parent/child sessions maintain
separate generations and snapshots; helpers cannot consume the working snapshot.

Scope resolution stays inside the known project/worktree boundary and includes
global notes. Broad ancestor workspace scopes are not inherited as product
scopes. Unknown boundary/scope degrades to global context, not all-project search.
Explicit MCP search remains available for deeper recall.

The adapter reads the existing hybrid index; it does not repair, migrate or
silently replace vector search with keyword-only search. Initialize a fresh
index through the normal MCP server and its explicit `brain_sync` operation.
After editing Markdown outside Brain or pulling vault files, request index
refresh separately. Missing/incompatible index and model drift are diagnostics.

Soft save reminders use meaningful milestones and successful Brain write
results. There is no hard Stop or compaction block. Compaction may receive
reference context but is not asked to save or use tools. A process closed before
the next working request may not show a pending reminder: save useful findings
during work and use `/brain-save` explicitly before leaving.

## When hints appear

Brain adds a short memory-tools reminder to the request copy of each recognized
user prompt, not to the stored transcript. Tool steps and retries reuse the
same reminder in place. This does not depend on getting a search hit.

Brain keeps stable project context at the start of the request. In OpenCode 2,
new guidance follows the current message or completed tool results, regardless
of which model you use. There is no model setting to enable. The previous
`SYMBIOSIS_BRAIN_OPENCODE_STABLE_PREFIX_MODEL` setting is no longer needed.
A pause alone never withdraws advice. Changes to the task, project or available
tools can invalidate it. Cross-project advice is confined to its admitted turn.
OpenCode 2 suppresses repeated notes separately for user prompts (30 minutes)
and actions (2 minutes). These windows control duplicate delivery, not how long
advice remains valid. Without a safe message boundary,
Brain skips dynamic delivery rather than moving hints into the system prompt.
The previous 16,000-character limit no longer blocks new hints. Each delivery
is still bounded. A hard memory guard can discard old replay state; compaction
starts a fresh history and does not receive pending guidance.
Cross-project hints are not retained for replay after withdrawal. Actual cache
reuse depends on the provider and the rest of the request. OpenCode 1 keeps
its existing system hook because its message hook also feeds saved summaries.

## Update, repair, disable and remove

For managed **0.8.1** installations use [`symbiosis-brain update`](https://github.com/Krill113/symbiosis-brain/blob/v0.8.2/docs/updating-brain.md). For a manual macOS connection use the [manual update guide](../docs/updating-brain.md#manual-opencode-on-macos). For 0.8.0 or earlier, follow the [earlier version instructions](../docs/updating-brain.md#other-installations) first. The updater stops on unverified OpenCode ownership or configuration.

For a separate repair, use `symbiosis-brain setup opencode --vault <existing-vault> --repair`. Repeat explicit `--config-dir` / `--node` arguments if used at installation. Quit OpenCode before repairing and restart afterwards.
Use `symbiosis-brain uninstall opencode` to disable/remove this adapter; unqualified `uninstall` retains the existing Claude-client behavior.

The local `.symbiosis-brain-install` directory holds ownership, backups and
recovery metadata. Setup, doctor and removal can recover interrupted operations;
doctor is not a guaranteed read-only operation. User edits produce conflicts
with preserved bytes rather than stale-snapshot overwrite. Keep recovery
metadata when resolving a conflict; do not delete it merely to silence doctor.

## Package and developer build

Generated `opencode/dist` is a versioned release asset. Installing or building a
Python wheel from the release source/sdist does not require Node build tools or
the maintainer's development `node_modules`. Management operations still require
the Node runtime.

To regenerate the asset using the pinned lockfile:

```powershell
npm ci --prefix opencode
npm --prefix opencode run typecheck
npm --prefix opencode run build:installer
node --experimental-strip-types --test opencode/tests/artifact.test.ts
```

The build uses TypeScript `transpileModule`, preserves runtime TS/TSX relative
imports, emits the installer ESM closure, includes the RPC lock helper and vendors
`jsonc-parser` with its license. The manifest records source/artifact SHA-256
hashes without environment paths or timestamps. CI regenerates and checks for
stale tracked output. Wheels map `opencode/dist` to `symbiosis_brain/opencode`;
sdists retain `opencode/dist` so wheel-from-sdist uses the same mapping.

See [installed-host acceptance](acceptance/installed-host.md) for what was
actually checked and what still belongs to deployment/field acceptance.

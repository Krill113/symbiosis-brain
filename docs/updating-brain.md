# Updating Brain to 0.7.7

<!-- symbiosis-brain-update v0.7.7 -->

Your agent can tell you when an update is available. Brain checks for compatible stable wheels in the background, at most daily in normal use. To read the cached result, run `symbiosis-brain update-status --json`; add `--refresh` to request a check. Set `SYMBIOSIS_BRAIN_UPDATE_CHECK=off` in the server and CLI environment to disable network checks. Offline, stale and unchecked results do not mean you have the latest release. Checking does not send vault data or install anything.

On an eligible local Windows desktop, Brain can also start a hidden tray companion. Open its icon to see the cached result, open an existing connected knowledge folder, or copy a request for your agent. `symbiosis-brain tray` starts it without a server or opens an existing companion. Windows can suppress or dismiss the transient tray notification; the result remains available in the tray and to your agent. Clicking a notification opens the widget, not the installer.

Use this guide only from the official `v0.7.7` tag. The official release must have both the PyPI package and the [tagged helper](https://github.com/Krill113/symbiosis-brain/releases/download/v0.7.7/symbiosis-brain-update-v0.7.7.pyz). If they are not available, stop rather than substituting a checkout, unofficial mirror, or another version.

Start from the published 0.7.6 package. If you have 0.7.5 or earlier, first follow the [0.7.6 guide](https://github.com/Krill113/symbiosis-brain/blob/v0.7.6/docs/updating-brain.md). Download the helper as a file, then run it with trusted Python 3.12+ **outside** the package environment being updated. Do not use the target's Brain shim or its virtual environment to run the helper.

```text
BASE_PYTHON -I symbiosis-brain-update-v0.7.7.pyz inspect --json
BASE_PYTHON -I symbiosis-brain-update-v0.7.7.pyz update --json
```

Replace `BASE_PYTHON` with the full path of the independent interpreter. For a uv tool installation, pass `--uv ABSOLUTE_UV_EXE` to `update`. The helper identifies the actual tool root and shim, preserves the existing interpreter, and invokes uv. For a dedicated pip venv, it invokes pip in that venv. Both install the pinned release from the official index; do not upgrade the package yourself before `inspect` and conflict resolution.

Configured and standard profiles are inspected together. Pass `--profile ADAPTER=ABSOLUTE_PATH` for a nonstandard existing Claude Code, OpenCode or Codex profile; pass `--mcp-config PATH` only for an explicitly known additional MCP configuration. For OpenCode JSONC, pass `--node ABSOLUTE_NODE_EXE`. Supply the same options to `inspect` and `update`.

If your Claude setup registers a bare `symbiosis-brain` command, keep that connection running and use the OS process viewer to inspect the Brain server process launched by the **specific Claude session/profile**. Match the executable image and arguments `serve --vault …` to that binding. On Windows, use Task Manager → Details (add the **Command line** column) or Process Explorer (check the parent/process tree and **Image** path). Record the absolute Brain launcher path, not a Python child or a path from another shell's `where`/`which`. Pass `--host-executable "REGISTRY=EXECUTABLE"` with the registry file named by `inspect` (normally `~/.claude.json`) and the observed launcher. If different sessions using that registry resolve the bare command differently, or only a Python child is visible, leave it blocked. Record the evidence before closing a Windows session that holds the launcher, then use the same path for the retry. This does not rebind the registration or change its arguments.

- When the helper reports an approval ID, it records the original bytes in its private update state. Ask the user about the **specific** replacement or pin change; repeat with `--approve ID` only for granted approvals. An unrelated local copy or an unverified layout is not authorization to overwrite. For unexpected conflicts report the exact paths; do not repair by force or guess a replacement.
- If a process holds files, ask the user to close the named client before retrying. Do not close it yourself. A pending journal after a manager or repair failure means completion/rollback was not confirmed; review its saved preimages before any manual recovery.
- `installed` means the target and required components were verified on disk, not that any existing session is already running it. Ask the user to restart the clients marked `restart_required`. `no_change` means the known group passed verification without an install. `needs_action` is not success; report the blocked group and whether other groups finished. No inspection or update step normally starts another server, copies a vault, or rebuilds an index.

Only supported existing integrations are updated. For an installer-owned OpenCode profile, the helper repairs the server and TUI plugin registrations together. An unrelated plugin is not a reason to remove it. If the helper reports a legacy recall plugin, an ambiguous TUI configuration or a changed owned entry, stop and review the named conflict; do not delete the user's configuration. Codex hook-trust decisions remain with the user. Editable installs are not converted to release packages.

After the requested restart, check the intended vault and, for clients with automatic recall, that a relevant Brain hint actually reaches a normal request without a manual search. If you cannot observe the restarted client, report the on-disk result and leave that runtime check pending.

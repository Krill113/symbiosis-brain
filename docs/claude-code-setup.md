# Symbiosis Brain for Claude Code

## Install

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed:

```bash
uv tool install symbiosis-brain
symbiosis-brain setup claude-code
```

Restart Claude Code and run `/brain-init`. The first run introduces the vault and asks a few questions to give the agent useful starting context. The default vault is `~/symbiosis-brain-vault`; use `symbiosis-brain setup claude-code --vault <path>` to choose another folder.

The setup adds a memory layer beside Claude Code's existing features. OpenCode and Codex have their own setup instructions; see [Get started](../README.md#get-started).

The default prompt hook reminds the agent of the memory tools on user requests,
not on each tool call. This is independent of the context thresholds. Custom
rules text and disabled rules stay in effect. Recognized service notifications
do not advance the rules counter.

## Upgrade or repair

From 0.7.8, run [`symbiosis-brain update`](https://github.com/Krill113/symbiosis-brain/blob/v0.8.1/docs/updating-brain.md) or choose **Update Brain** in the Windows tray. [Updating from 0.7.7](https://github.com/Krill113/symbiosis-brain/blob/v0.7.8/docs/updating-brain.md) takes a different first command. Keep your global instructions; do not replace them to get an update through.

For a developer-managed editable install, close all clients using that installation first (a running Windows server can block replacement and leave an incomplete environment). From a separate terminal, update the checkout, reinstall with `uv tool install --editable . --force` and use the checkout's existing repair procedure. `symbiosis-brain setup claude-code --repair` is a repair command, not the release update path.

Run `symbiosis-brain uninstall` to remove the Claude Code integration. Uninstall preserves the vault. To diagnose problems without upgrading, start with `symbiosis-brain doctor`.

## Recall and configuration

`/brain-tools` lets you add guidance for your own tools. Per-install routes live in the vault's `tool-routing.local.json` and are not indexed as notes. See [cross-project recall](../README.md#cross-project-recall) for the opt-in external layer.

| Setting | Default | Purpose |
| --- | --- | --- |
| `SYMBIOSIS_BRAIN_RECALL_ENABLED` | `true` | Automatic prompt recall |
| `SYMBIOSIS_BRAIN_RECALL_TOP_K` | `5` | Maximum ordinary recall hits |
| `SYMBIOSIS_BRAIN_SAVE_THRESHOLDS` | `25,35,45` | Context percentages for save reminders |
| `SYMBIOSIS_BRAIN_SAVE_DELTA_GUARD` | `10` | Minimum context growth before another reminder |
| `SYMBIOSIS_BRAIN_ROUTING_MODE` | `decompose` | Tool guidance output mode |
| `SYMBIOSIS_BRAIN_RULES_ENABLED` | `true` | Periodic tool-roster reminder |
| `SYMBIOSIS_BRAIN_DEDUP_MIN` | `0.5` | Overlap threshold for write-time duplicate hints; `0` turns them off |
| `SYMBIOSIS_BRAIN_DEDUP_MAX_SHOWN` | `2` | Maximum similar notes in a duplicate hint; `0` turns hints off |

Search logs are stored locally in `<vault>/.index/brain.db`. They can include prompt text, truncated to 2,000 characters, and are rotated after 90 days. `brain_report` summarizes retrieval and which notes were opened. Set `SYMBIOSIS_BRAIN_RETRIEVAL_LOG=off` to disable logging for the server and hooks. In `~/.claude/symbiosis-brain-pre-action.json`, `"retrieval_log_enabled": false` disables hook logging only; the environment setting takes precedence.

If you edit or sync Markdown outside Brain and semantic search still shows the old contents, run `brain_sync` to refresh the index. This is separate from Git synchronization. On Windows, a vault near the drive root can help avoid path-length limits; `brain_sync` reports unreadable files under `failed`.

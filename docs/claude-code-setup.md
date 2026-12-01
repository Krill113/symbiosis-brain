# Symbiosis Brain for Claude Code

## Install

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed:

```bash
uv tool install symbiosis-brain
symbiosis-brain setup claude-code
```

Restart Claude Code and run `/brain-init`. The first run introduces the vault and asks a few questions to give the agent useful starting context. The default vault is `~/symbiosis-brain-vault`; use `symbiosis-brain setup claude-code --vault <path>` to choose another folder.

The setup adds a memory layer beside Claude Code's existing features. OpenCode and Codex have their own setup instructions; see [Get started](../README.md#get-started).

## Upgrade or repair

1. Close Claude Code before upgrading. On Windows, a running Brain process can hold the installed executable open.
2. Run `uv tool upgrade symbiosis-brain`. If you installed an exact version from PyPI, explicitly install the version you want instead of assuming `uv tool upgrade` will move the pin.
3. Run `symbiosis-brain setup claude-code --repair` to refresh Brain's installed hooks and skills.
4. Run `symbiosis-brain doctor`, then restart Claude Code.

For an editable install, update the checkout and run `uv tool install --editable . --force` from it instead of step 2. A package upgrade alone does not refresh the installed integration. See the [release notes](release-notes/) for version-specific guidance.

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

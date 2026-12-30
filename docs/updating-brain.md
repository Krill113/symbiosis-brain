# Updating Brain to 0.8.2

<!-- symbiosis-brain-update v0.8.2 -->

**On 0.8.1?** For a managed installation run `symbiosis-brain update` or choose **Update Brain** when offered in the Windows tray. Do not upgrade the package first. For a manually connected Mac see [below](#manual-opencode-on-macos).

**Before restarting:** upgrade every installation that uses the same knowledge folder. Close the clients using it before replacing locked files. Do not reopen an old server alongside a new one: an older server with an explicit BGE setting can reverse the migration. Keep a recoverable backup of the folder and client settings.

**For agents:** run the supported command and report the outcome. If blocked, relay the specific next action. Do not kill processes, unpack the updater, change a profile, convert a source checkout or bypass a failed verification.

## What the result means

On Windows exit code `3` means **handed off**, not success. Wait for the worker's final line in the same terminal (or capture stdout through EOF). If no result arrives, do not report success.

- `installed`: verified on disk, not yet in running sessions.
- `no_change`: the checked connections need no change.
- `needs_action`: read the reason before proceeding. For locked files, close the indicated clients and repeat from a separate terminal. For a changed file or a version pin, review the exact proposed change and backup before adding `--approve ID`. If installation was interrupted, preserve the recovery record; do not retry blindly.

## Search and restart

For the first rebuild, run **one updated Brain MCP server per vault**, not just one client. OpenCode can start a server for each open folder. Even saving a profile can trigger a reload. Quit clients before editing settings and make sure no Brain server is still using that vault.

Brain downloads multilingual E5 and rebuilds older BGE indexes, even with `SYMBIOSIS_BRAIN_EMBED_MODEL=BAAI/bge-small-en-v1.5` set. Other models are not automatically replaced. Your chat model and note files are unchanged.

1. If your client starts only one server, open it. Otherwise, keep the client closed and run `symbiosis-brain serve --vault "<vault-path>"` in a separate terminal instead. Use the updated executable, the actual vault path and the same server environment as the client.
2. Allow time for the download and rebuild. For a standalone migration, look for a new `Embeddings published under intfloat/multilingual-e5-small-int8` in `<vault>/.index/serve.log`. Stop the standalone server before reopening the client. An already migrated index does not need another rebuild.
3. In the client, check `brain_status`: correct vault, expected running and installed versions, E5 active, no pending transition and vector index in sync. `Ready: yes` and matching counts alone can still describe the old index. Try `brain_search` before reopening other clients. For automatic recall, also check a normal question without a manual search.

If the transition stays pending, check disk space, access to the model weights and the log for lock errors. Close all servers for that vault and retry with one updated server. Repeating a search is not a restart.

To deliberately switch back to BGE, set both `SYMBIOSIS_BRAIN_EMBED_MODEL=BAAI/bge-small-en-v1.5` and `SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE=1` for the server doing the rebuild. Restart one server and verify the requested model as above. To return to E5, remove the keep flag and explicitly request `SYMBIOSIS_BRAIN_EMBED_MODEL=intfloat/multilingual-e5-small-int8`. Keep server choices consistent across clients.

## Manual OpenCode on macOS

For an existing **dedicated, manually managed** `uv tool` installation, confirm the tool and vault first. This path does not repair other clients or managed installations. Quit OpenCode and other users of that tool. Save the active profile and original install options, including the version pin. From a separate terminal, for a standard installation without extra options:

```sh
uv tool install --force 'symbiosis-brain==0.8.2'
symbiosis-brain --version
```

This replaces the tool and sets a new exact pin. Do not use it to bypass a blocked managed update or replace an editable install. Preserve working MCP and skills entries. In an old manual registration using the package's `python -c` launcher, insert `-I` as a separate argument just before `-c` to isolate imports from the workspace. Keep the same virtual environment's Python path, vault and other settings. [Review the OpenCode 2 example](../opencode/README.md#macos-manual-setup) to check paths and optionally try experimental hints; printing it is not an update. Restore the original installation and settings if needed, keeping shared clients on compatible versions. Follow the restart checks above.

## Manual Hermes Agent

The updater does not manage Hermes profiles. Use the [manual guide](hermes-quickstart.md) for a dedicated installation. Do not share that runtime with an automatically managed client.

## Rollback

Stop all clients using the affected installation. Keep the failed state and any recovery records. Restore the backed-up runtime or reinstall its exact previous version with the same manager and options, then restore the matching client settings and managed resources together. Preserve newer notes separately before restoring a vault backup. Verify the running and installed versions, folder, model and a known search with one server before reconnecting other clients.

## Other installations

- **No uv, dedicated pip environment:** use a trusted base Python 3.12+ outside that environment. [Download the official updater](https://github.com/Krill113/symbiosis-brain/releases/download/v0.8.2/symbiosis-brain-update-v0.8.2.pyz) from the [release](https://github.com/Krill113/symbiosis-brain/releases/tag/v0.8.2). Verify its published SHA-256, then run `python -I symbiosis-brain-update-v0.8.2.pyz apply`.
- **Editable installation:** follow the [source checkout procedure](claude-code-setup.md#upgrade-or-repair), not a conversion to PyPI. If `update-status --json` reports `"update_path": "source-checkout"`, use this procedure even when the release state is `available`.
- **Earlier versions:** start with the guide for the applicable earlier transition. From 0.8.0 use the [0.8.1 guide](https://github.com/Krill113/symbiosis-brain/blob/v0.8.1/docs/updating-brain.md) first; from 0.7.10 use the [0.8.0 guide](https://github.com/Krill113/symbiosis-brain/blob/v0.8.0/docs/updating-brain.md) before that. Use the matching tagged helper for each intermediate release, not a command that selects the newest release.

`symbiosis-brain update-status --json` reads the cached release check; `--refresh` requests a new one. Set `SYMBIOSIS_BRAIN_UPDATE_CHECK=off` to disable background checks. The release archive retains `inspect --json` and `update --json` for advanced use. Use `--help` for nonstandard profiles. Never guess an unverified launcher or grant a client's hook trust on someone else's behalf.

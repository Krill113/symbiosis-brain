# Updating Brain to 0.8.1

<!-- symbiosis-brain-update v0.8.1 -->

**On 0.8.0?** For a managed installation run `symbiosis-brain update` or choose **Update Brain** when offered in the Windows tray. Do not upgrade the package first. For a manually connected Mac see [below](#manual-opencode-on-macos).

**Before restarting:** upgrade every installation that uses the same knowledge folder. Close the clients using it before replacing locked files. Do not reopen an old server alongside a new one: an older server with an explicit BGE setting can reverse the migration. Keep a recoverable backup of the folder and client settings.

**For agents:** run the supported command and report the outcome. If blocked, relay the specific next action. Do not kill processes, unpack the updater, change a profile, convert a source checkout or bypass a failed verification.

## What the result means

On Windows exit code `3` means **handed off**, not success. Wait for the worker's final line in the same terminal (or capture stdout through EOF). If no result arrives, do not report success.

- `installed`: verified on disk, not yet in running sessions.
- `no_change`: the checked connections need no change.
- `needs_action`: read the reason before proceeding. For locked files, close the indicated clients and repeat from a separate terminal. For a changed file or a version pin, review the exact proposed change and backup before adding `--approve ID`. If installation was interrupted, preserve the recovery record; do not retry blindly.

## Search and restart

Start **one** updated client first. Brain downloads multilingual E5 and rebuilds the vector index for an older BGE installation. An existing `SYMBIOSIS_BRAIN_EMBED_MODEL=BAAI/bge-small-en-v1.5` alone no longer prevents this. Other models are not automatically replaced. Your chat model and note files are unchanged by the model switch.

Check `brain_status` for the expected folder, running and installed versions, active embedding model and vector index. If a transition is pending, check disk space, access to the model weights and other clients using the index. Close them and restart one updated client to retry. Check `brain_search`, then reopen the other updated clients. For integrations with automatic recall, verify a relevant hint on a normal question without a manual search.

To deliberately switch back to BGE, set both `SYMBIOSIS_BRAIN_EMBED_MODEL=BAAI/bge-small-en-v1.5` and `SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE=1` for the server doing the rebuild. Use one client, restart and verify as above. To return to E5, remove the keep flag and explicitly request `SYMBIOSIS_BRAIN_EMBED_MODEL=intfloat/multilingual-e5-small-int8`. Keep server choices consistent across clients.

## Manual OpenCode on macOS

For an existing **dedicated, manually managed** `uv tool` installation, confirm the tool and vault first. This path does not repair other clients or managed installations. Quit OpenCode and other users of that tool. Save the active profile and original install options, including the version pin. From a separate terminal, for a standard installation without extra options:

```sh
uv tool install --force 'symbiosis-brain==0.8.1'
symbiosis-brain --version
```

This replaces the tool and sets a new exact pin. Do not use it to bypass a blocked managed update or replace an editable install. Preserve working MCP and skills entries. In an old manual registration using the package's `python -c` launcher, insert `-I` as a separate argument just before `-c` to isolate imports from the workspace. Keep the same virtual environment's Python path, vault and other settings. [Review the OpenCode 2 example](../opencode/README.md#macos-manual-setup) to check paths and optionally try experimental hints; printing it is not an update. Restore the original installation and settings if needed, keeping shared clients on compatible versions. Follow the restart checks above.

## Other installations

- **No uv, dedicated pip environment:** use a trusted base Python 3.12+ outside that environment. [Download the official updater](https://github.com/Krill113/symbiosis-brain/releases/download/v0.8.1/symbiosis-brain-update-v0.8.1.pyz) from the [release](https://github.com/Krill113/symbiosis-brain/releases/tag/v0.8.1). Verify its published SHA-256, then run `python -I symbiosis-brain-update-v0.8.1.pyz apply`.
- **Editable installation:** keep it developer-managed. Follow the [source checkout procedure](claude-code-setup.md#upgrade-or-repair), not a conversion to PyPI.
- **Earlier versions:** start with the guide for the applicable earlier transition. The previous [0.8.0 guide](https://github.com/Krill113/symbiosis-brain/blob/v0.8.0/docs/updating-brain.md) covers the 0.7.10 baseline. Use the matching tagged helper for each intermediate release, not a command that selects the newest release.

`symbiosis-brain update-status --json` reads the cached release check; `--refresh` requests a new one. Set `SYMBIOSIS_BRAIN_UPDATE_CHECK=off` to disable background checks. The release archive retains `inspect --json` and `update --json` for advanced use. Use `--help` for nonstandard profiles. Never guess an unverified launcher or grant a client's hook trust on someone else's behalf.

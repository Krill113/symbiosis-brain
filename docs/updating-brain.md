# Updating Brain to 0.7.8

<!-- symbiosis-brain-update v0.7.8 -->

**Already on 0.7.8 or later?** Select **Update Brain** when the Windows tray offers an update, or run `symbiosis-brain update`. An agent can run that same command. Checking for updates does not install anything.

## First update from 0.7.7

The old version has no `update` command or Update button. With uv installed, run this once from a terminal or ask your agent to run it:

```sh
uvx --isolated --python 3.13 --no-config --default-index https://pypi.org/simple --from symbiosis-brain==0.7.8 symbiosis-brain update --bootstrap
```

This runs the new updater separately from the installation it replaces. It checks existing connections, including dedicated pip environments. Do not upgrade the package first. Leave your global instructions, skills, configuration and working copies in place.

**For agents:** run the command, report the outcome and stop. If blocked, relay the specific next action. Do not unpack the updater, write scripts, kill processes, convert a source checkout, edit profiles or run setup to bypass a check.

## What the result means

On Windows the installed `update` launcher must exit before its files can be replaced. Exit code `3` means **handed off**, not success or failure. Wait for the final line from the worker in the same terminal (or capture stdout through EOF). If no result arrives, do not report success. The one-time bootstrap runs outside the installation and returns its result directly.

- `installed`: the new version is verified on disk. Restart only the clients named in the result. Existing sessions do not switch versions in place.
- `no_change`: the checked connections need no change.
- `needs_action`: the update did not finish for every connection. If a client holds files open, close it, repeat the same command outside that client, then reopen it. For a requested replacement, check the exact file and backup or version pin. Add `--approve ID` to the same command only if you agree. Do not retry a partial installation blindly: keep the reported recovery record.

After restarting, check Brain's running version and knowledge folder. For integrations with automatic recall, check that a normal question gets a relevant hint without manual search.

## Other installations

- **No uv, dedicated pip environment:** use a trusted base Python 3.12+ outside that environment. [Download the official updater](https://github.com/Krill113/symbiosis-brain/releases/download/v0.7.8/symbiosis-brain-update-v0.7.8.pyz) from the [release](https://github.com/Krill113/symbiosis-brain/releases/tag/v0.7.8). Verify the SHA-256 shown there, then run `python -I symbiosis-brain-update-v0.7.8.pyz apply`.
- **Editable installation:** keep it developer-managed. Follow the [source checkout procedure](claude-code-setup.md#upgrade-or-repair), not a conversion to PyPI.
- **Older than 0.7.7:** see the [previous release guide](https://github.com/Krill113/symbiosis-brain/blob/v0.7.7/docs/updating-brain.md). This release supports the published 0.7.7 baseline.

For diagnostics, `symbiosis-brain update-status --json` reads the cached release check; `--refresh` requests a new one. Set `SYMBIOSIS_BRAIN_UPDATE_CHECK=off` to disable background checks. The release archive retains `inspect --json` and `update --json` for advanced use. Use `--help` for nonstandard profiles. Never guess an unverified launcher or grant a client's hook trust on someone else's behalf.

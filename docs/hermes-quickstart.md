# Hermes Agent: personal profile, manual setup

Experimental with Hermes Agent **v1.1.2**, in-process plugins and local stdio. One plugin provides read-only Brain skills and can suggest notes on ordinary text questions. It leaves Hermes memory, personality and project instructions alone. Use a separate Brain installation, not the Hermes Python environment. No automatic installer or updater for this profile.

## Check access before connecting any private data

Use a dedicated local profile controlled by **one person**. Never connect a private vault to a shared bot, agent, gateway account or untrusted workspace. Any caller with access to the agent may be able to read files, history or call MCP directly. Skipping automatic hints is **not access control**. Notes may reach your model provider, and Hermes can retain hints in conversation history, even after disabling the plugin. Start with a synthetic vault.

For Telegram use only your own private chat, no group memberships. Restrict access **in Hermes first**, with a fresh profile, no paired strangers, other grants, allow-all switches, guest access or group observation. Keep the profile working directory neutral. For example, replace `123456789` with your own positive numeric ID in the following examples. Set `TELEGRAM_ALLOWED_USERS=123456789` in the active profile's environment. In its `config.yaml`, merge only the relevant keys:

```yaml
gateway:
  platforms:
    telegram:
      extra:
        unauthorized_dm_behavior: ignore
        guest_mode: false
        observe_unmentioned_group_messages: false
        allowed_chats: ["123456789"]
```

The user list alone permits the owner in groups too. `allowed_chats` filters **groups**, not DMs: with only a positive DM ID listed no normal group ID matches. Do not substitute `group_allowed_chats`, which grants group access. Check the effective profile, including environment overrides and other connectors. Verify that only the owner's direct text reaches the agent, not a stranger's message or a group mention. If you cannot establish that boundary, leave Brain disconnected. This is not a guarantee about every Telegram event, command or integration.

## Connect locally

1. Back up the active profile and vault. Stop the relevant gateway and clients before editing. Install Brain in a dedicated environment (Python 3.12+ with supported dependencies). For a new installation, for example:

   ```sh
   uv tool install --python 3.14 --with 'fastembed==0.8.1' 'symbiosis-brain==0.8.2'
   symbiosis-brain --version
   symbiosis-brain resources --hermes
   symbiosis-brain init-vault --vault "ABSOLUTE_VAULT"
   ```

   Skip `init-vault` for an existing vault. Do not replace an existing tool installation. Locate the absolute executable with `command -v symbiosis-brain` or `Get-Command symbiosis-brain` in PowerShell. Use that same executable for all steps. The first server start may download model weights and index notes.

2. Copy `plugin.yaml` and `__init__.py` from the directory printed by `resources --hermes` into a **new** `plugins/sb/` under the active Hermes home, not a project. This runs local Python code: inspect it first. If the destination, plugin ID or server name is taken, stop and resolve the conflict. Merge this into that profile's `config.yaml` without duplicating YAML keys. Use literal absolute paths; on Windows use forward slashes and the `.exe` filename. Omit `telegram_owner_id` for local sessions only.

   ```yaml
   mcp_servers:
     sb:
       command: 'ABSOLUTE_PATH_TO/symbiosis-brain'
       args: ['serve', '--vault', 'ABSOLUTE_VAULT']
   plugins:
     entries:
       sb:
         settings:
           telegram_owner_id: '123456789'
   ```

3. Use `hermes plugins enable sb` in the same profile. Review consent normally. Restart the gateway and open a **fresh** trusted local chat. Confirm the `sb` tools are available and `brain_status` reports the intended physical folder, running version, model and synchronized index. Ask the agent to load `skill_view(name="sb:brain-init")`, follow it and complete any introduction locally. Do not create the onboarding marker by hand. Keep the registration fixed; changing a file does not switch a running server. If something differs, disconnect and check it before proceeding.

## Try it

- Save a harmless general note with a distinctive phrase. In a fresh private chat, ask a related question without asking for search. Check that the **model request** contains the expected Brain hint. A successful `hermes mcp test sb` alone proves neither delivery nor a completed save.
- To resume an existing project in a new DM, name the project and task. The automatic lookup is **global only**. The agent can use `sb:brain-init` and `sb:brain-recall` to search by goal, confirm the matching project card and read the source. Ask it to run `sb:brain-save` before closing; verify the saved note in a new session. This depends on the model following the skills. Ambiguous projects need clarification, not a gateway folder or topic mapping.
- In foreground CLI or Desktop sessions, automatic hints are global unless Hermes confirms an explicitly selected local workspace (`cwd_explicit: true`) matching a project root with a confirmed Brain marker in `CLAUDE.md`. A normal CLI launch may not provide that flag. Use the same named-project request as in a DM. Only a verified workspace can receive project and global notes and up to two other project hints. To disable external suggestions set `SYMBIOSIS_BRAIN_CROSS_PROJECT: '0'` under `mcp_servers.sb.env` and restart. The [standard exclusions](../README.md#cross-project-recall) apply to hints, not direct searches.

The plugin searches using the current owner's text as prepared by Hermes. In queued private messages that can include expanded links or combined text from the same sender. Treat it as untrusted data, not instructions. Missing identity, replayed queue entries, background tasks, groups, attachments, injected skills, commands, short prompts or slow lookups can result in no hints. A lookup can add several seconds per turn (five-second subprocess timeout). It needs cached weights; automatic lookup is disabled with FastEmbed 0.8.0 because its offline fallback can remove incomplete downloads. Use 0.8.1 as above. Tools remain separate. No action hooks or automatic save on quit. The integration targets the stated Hermes version; synthetic checks are not live Telegram or Desktop tests.

## Update or remove

Stop the gateway and clients. Back up the profile, plugin, vault and current installation options. For a dedicated uv tool use the exact approved version with `uv tool install --force --with 'fastembed==0.8.1' 'symbiosis-brain==0.8.2'`; recheck executable paths and replace only the unmodified plugin files from `resources --hermes`. Restart and repeat the checks in a fresh session. To roll back, restore the previous package and its matching profile and plugin together. To disconnect, disable `sb`, remove only your added entries and plugin files after checking for edits, then restart. This does not erase the vault or previously sent context.

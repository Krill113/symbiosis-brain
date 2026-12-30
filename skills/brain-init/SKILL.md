---
name: brain-init
description: >
  Load Symbiosis Brain context at session start. MUST use at the beginning of
  every new conversation or when switching to a different project. Loads user
  profile, project context, umbrella ecosystem-context, and resolves scope via
  CLAUDE.md marker.
---

# Brain Init — Session Context Loading (post-C1)

## Client compatibility

Names such as `brain_status` and `brain_read` below are logical Brain operation
names. Use the actual exposed tool with the matching operation; the MCP prefix
differs by client. The ritual and its ordering stay unchanged.

### Hermes Agent (personal profile)

Use `skill_view` with `sb:` names for every Brain skill. Use the actual `sb`
MCP tools and verify `brain_status` against the intended vault before proceeding.
If unavailable or mismatched, stop Brain work; never guess a folder. Do not use
Claude-specific commands. For local setup use that installation's `brain-cli`
and confirmed absolute vault for the marker check and onboarding; run scope
commands only for a verified local project.

In messaging, use an already onboarded vault. Skip filesystem probes, scope
commands, registration and repair. Follow Steps 1–2 and the shared-folder
checklist in Step 3: search by goal/name without a scope to find an existing
project, read its card and verify the source. Never use the gateway directory.
Ask if ambiguous; with no match use only general context, not a new project.
Use Steps 4–4.6 for a confirmed match and Step 6. Do not expose private paths.

### Codex

Use native skill invocation for `brain-welcome` and `brain-project-init` when it
is available. Otherwise resolve the installed canonical skill root with
`symbiosis-brain resources --skills` (a host may also expose it under
`$CODEX_HOME/skills`), read its canonical `SKILL.md`, and execute the original
ritual. Never invent a `Skill` tool call. For scope commands, prefer the installed
`brain-cli`; if unavailable, use the current interpreter as
`"<absolute current interpreter>" -m symbiosis_brain.scope_cli`. Do not use `uv run --directory`
for a wheel-only install. Prefer explicit `SYMBIOSIS_BRAIN_VAULT` and
`SYMBIOSIS_BRAIN_TOOLS`.

### OpenCode

The package `skillsDir` is registered through `skills.paths`; use native skill
invocation for `brain-welcome` and `brain-project-init`, or read their canonical
`SKILL.md` from that resource and execute the original ritual. Resolve paths from
`SYMBIOSIS_BRAIN_OPENCODE_VAULT`, `SYMBIOSIS_BRAIN_OPENCODE_TOOLS`, and
`SYMBIOSIS_BRAIN_OPENCODE_PYTHON`; run the latter with
`-m symbiosis_brain.scope_cli`. Do not use `uv run --directory`.

OpenCode 2 may not expose these variables to shell tools. For a known **local**
profile, use the same local Brain MCP registration OpenCode actually loaded:
read only its command's absolute Python executable and `--vault` value. Never
print the whole profile or its credentials. Check that the vault matches
`brain_status` before using it. Substitute those verified values wherever this
ritual (including project onboarding) names the OpenCode variables; do not
persist them in the user's environment. If the registration is ambiguous, or
the tool runs remotely and cannot access those local paths, use only read-only
MCP context; do not guess a vault or run local setup commands there.

### Claude Code (default)

Keep the existing Claude behavior below unchanged, including its installed skills,
MCP tools, environment, and shell fallbacks.

## When to use

- Beginning of every new conversation.
- Switching to a different project context.
- After a long break in the same session.

## Procedure

### Step 0: First-time onboarding check

**Native clients — resolve the vault before probing its marker:**

- **Codex:** use explicit `SYMBIOSIS_BRAIN_VAULT` when present. Otherwise inspect
  `codex mcp get symbiosis-brain --json` and resolve the registered `--vault`
  argument or `SYMBIOSIS_BRAIN_VAULT` from the registered server environment.
  MCP registration environment is configuration data, not inherited parent
  environment. Call logical `brain_status` and require its Vault to be the same
  physical vault.
- **OpenCode:** map `SYMBIOSIS_BRAIN_OPENCODE_VAULT` to the
  `SYMBIOSIS_BRAIN_VAULT` placeholder used below, then call logical
  `brain_status` and require the same physical vault.
- If status is unavailable but there is a known resolved vault, that is not a
  vault mismatch: read `<resolved-vault>/MEMORY.md` if readable, do not run
  welcome or any write, do not execute the marker probe below, skip Steps 3-5,
  and continue the session without MCP. Report limited recall.
- If status reports that the physical vault differs, stop Brain initialization
  and report the mismatch.
- If the resolved path is unknown, report that fallback memory is unavailable,
  do not guess a path, and continue the session without Brain memory.

**Claude Code default:** use the existing environment-backed probe below.

Before any other initialization, check whether this vault has been onboarded.

```bash
test -f "$SYMBIOSIS_BRAIN_VAULT/.sb-initialized" && echo present || echo absent
```

- If `present` → continue to Step 1 (normal bootstrap, welcome was done previously).
- If `absent` → invoke skill `brain-welcome`. After it returns, the marker exists; continue to Step 1.

This step runs at most once per vault (welcome-skill writes the marker on success).
If welcome-skill fails before writing the marker, the next session retries.

### Step 1: Verify MCP server

**Native clients:** follow Step 0 on failure. Read only `<resolved-vault>/MEMORY.md` if available; with no resolved path, report no memory.

**Claude Code default:** keep the original fallback below.

Call `brain_status`. If it returns an error:
- Inform the user: "Symbiosis Brain MCP unavailable, falling back to MEMORY.md".
- Read MEMORY.md for basic context.
- Skip Steps 2–5 — those require MCP.
- Continue without MCP tools for this session.

### Step 2: Load critical facts (L0)

With MCP, always call `brain_read("CRITICAL_FACTS.md")`.

### Step 3: Detect & validate scope

**One shared folder, different tasks.** Resolve the launch directory below. A normal project still follows its marker. For a shared workspace (unrelated activities), an unmarked folder without a clear project, or a task outside the launch project, use this checklist instead of registering or repairing the root. Repeat when the goal changes or resumes, not on every message.

1. **No topic yet?** Keep shared context only; go to Step 6. Don't ask the user to organize memory.
2. **Find before creating.** Use `brain_search(query=<goal and distinctive names>, mode="gist")` across permitted topics. Check likely cards and handoffs, including aliases. Before creating, check `reference/scope-taxonomy.md` for another name. Its `Whitelist` lists registered topics, not access rights. A missing row is normal for new work; register it during onboarding without asking for a technical approval. Respect actual client permissions and user limits, including requests not to save. If two matches would lead to different work, ask one plain question. A failed lookup isn't a new topic.
3. **Match?** Read `brain_read(path="<scope>/<scope>.md")` as in Step 4. Use that scope and its own umbrella, not the last chat's. A new task for the same goal stays there. Example: “compare shipping for those headphones” belongs to the existing shopping plan, not a new `shipping` project.
4. **No match?** Answer a one-off question without registering anything. For work to resume (a plan, recurring activity or files to maintain), pick a short kebab-case name based on the goal. Check `brain_list(scope=<scope>, strict=true)` for that exact name. On collision verify the card; reuse a match or pick and check a different name. Stop on errors. For example, use `trip-planning` for an ongoing itinerary, not one scope per booking.
5. **Place the work.** Starting chats in one folder does not mean all files must sit at its root. For new files, default to a permitted activity subfolder; check its marker for conflicts. Respect explicit file locations; don't move existing files. For a new scope call `brain-project-init` with the scope, known purpose and dedicated child path. Without a dedicated folder (including files explicitly kept at the root), call it memory-only (omit `project_path`). Both require a card and a `Whitelist` row. Continue at Step 4. Never rebind the shared root or switch other sessions.

Use `brain-cli scope-resolve` to compute the canonical scope. Path to the tools repo
comes from `$SYMBIOSIS_BRAIN_TOOLS` (exported by SessionStart hook).

**Native clients — scope resolve:**

- **Codex:** run `brain-cli scope-resolve "$PWD"`. If the installed command is
  unavailable, run `"<absolute current interpreter>" -m
  symbiosis_brain.scope_cli scope-resolve "$PWD"`.
- **OpenCode:** run `"$SYMBIOSIS_BRAIN_OPENCODE_PYTHON" -m
  symbiosis_brain.scope_cli scope-resolve "$PWD"`.
- Do not use the Claude `uv --directory` examples for a wheel-only native install.

**Claude Code default — Windows** — PowerShell first (the bash subshell launched by Claude Code may lack `uv` on PATH):

```powershell
uv run --directory "$env:SYMBIOSIS_BRAIN_TOOLS" brain-cli scope-resolve "$PWD"
```

**Claude Code default — macOS/Linux** — bash:

```bash
uv run --directory "$SYMBIOSIS_BRAIN_TOOLS" brain-cli scope-resolve "$PWD"
```

**Claude Code default fallback:** If the primary call returns `uv: command not found` — retry through the other shell (PowerShell↔bash). If `$SYMBIOSIS_BRAIN_TOOLS` is unset, check `settings.json` env block for the absolute path, or use the module entry-point as a last resort:

```bash
uv run --directory "$SYMBIOSIS_BRAIN_TOOLS" python -m symbiosis_brain.scope_cli scope-resolve "$PWD"
```

The CLI returns one of:

| `source`         | meaning                                    | next action                                           |
|------------------|--------------------------------------------|-------------------------------------------------------|
| `marker_v1`      | `<project>/CLAUDE.md` has v1 marker        | use `scope` + `umbrella` from output                  |
| `marker_future`  | marker version ≥ 2 (newer client wrote it) | run `brain-project-init` with `mode=migration`        |
| `hook`           | no marker found, fell back to basename     | check vault — see Step 3.1                            |

If `source=marker_v1` AND `marker_status=draft`: scope is provisional. Read `<scope>/<scope>.md (legacy fallback: projects/<scope>.md)` — if `## Зачем` body is `TODO`, prompt the user to flesh it out (one short message, single attempt; don't pester).

#### Step 3.1: Vault check when source=hook

Call `brain_list(scope=<scope>, strict=true)` so global notes don't count as a project. On older servers check the returned scopes yourself. A failed lookup is not an empty result.
- If present → confirm the card matches this activity before Step 4. For a name collision, choose another scope; don't repurpose an unrelated card.
- If absent → run `brain-project-init` for the actual project. After onboarding a folder, re-read its CLAUDE.md marker via `brain-cli parse-marker`.

### Step 4: Load project context (L1)

Read `<scope>/<scope>.md` directly with `brain_read` (legacy: `projects/<scope>.md`). Use the card as a starting point. Prioritize the requested topic or the latest handoff over old status sections. Reuse the result in Steps 4.5–4.6.

If `brain_read` returns `Error: READ_TOO_LARGE`, the card is present, not missing. Do not run recovery or try a fallback path. Use `view=outline` to find relevant sections, then `view=section` by unique name or by `heading_offset` with `expected_revision` from the outline. If the outline is empty or unhelpful, or if needed context is in the preamble or frontmatter, read the same card with `view=raw` starting at its first bounded page. For each additional page you need, repeat the original `path`, `view`, and section selector (if any), and pass `next_position` unchanged as `position`. Do not re-read the full card.

The normal card response may omit relationship fields. When the marker names an umbrella or the task needs project relationships, use `brain_read(path="<scope>/<scope>.md", view="raw")` on the actual card path for missing metadata. Reuse an existing raw page or start with raw instead of reading twice when the need is known. Read only through the first closing frontmatter delimiter for `umbrella`, `role`, `dependencies` and `dependents`; never infer them from YAML examples in the body.

Budget: 1–3K tokens. For cards >15K bytes (~4K tokens), skip the Step 4.5 search.

### Step 4.5: Umbrella-aware bootstrap (only if umbrella ≠ null)

If the marker (or the project-card frontmatter loaded in Step 4) names an `umbrella`:

1. `brain_read("wiki/<umbrella>-ecosystem-map.md")` — silently skip if absent.
2. From the project-card frontmatter (already loaded in Step 4) — note `dependents` and `dependencies` arrays. **Do not re-read the project card.**
3. `brain_search(scope=<umbrella>, limit=3)` — recent cross-cutting decisions/patterns.

Total budget for this step: ~1.5K tokens. Mention dependents in the briefing if the project has `role=shared-library`.

### Step 4.6: Surface latest handoff (if exists)

Only when resuming:
1. “Continue” → start with the newest `## Handoff YYYY-MM-DD` (last 14 days), not Current Status. Named topic → find its handoff instead. Check the last update, including same-day corrections.
2. Recover the goal, reason, decision and next step. For gaps use `brain-recall`: read the matching linked decision or example. Apply corrections over earlier plans. Verify stale leads. If the task remains unclear, ask.

### Step 5: Recovery scenarios

**Native clients:** when a branch below says Edit, use the actual native
file-edit capability. Do not issue a fake `Edit` tool call. Claude Code keeps the
original Edit behavior below.

Apply folder recovery only to a verified project directory. For a memory-only topic or a shared root used to reach another project, go to Step 6 without touching the root marker.

The following pathological states are handled silently in priority order:

- **Marker missing, `<scope>/<scope>.md (legacy fallback: projects/<scope>.md)` exists** → propose: "Маркер CLAUDE.md потерялся, восстановить из vault?". On yes, write marker via Edit (append at EOF). One question max. **Marker format** (single line, comma-separated `key=value` pairs):
  ```
  <!-- symbiosis-brain v1: scope=<scope>[, umbrella=<umbrella>][, status=<status>] -->
  ```
  Examples:
  - `<!-- symbiosis-brain v1: scope=symbiosis-brain -->` (no umbrella)
  - `<!-- symbiosis-brain v1: scope=acme-net, umbrella=acme -->` (with umbrella)
  - `<!-- symbiosis-brain v1: scope=newscope, status=draft -->` (provisional)
- **Marker present, `<scope>/<scope>.md (legacy fallback: projects/<scope>.md)` missing** → run `brain-project-init` with `mode=recovery` and pre-filled scope/umbrella from the marker. Skill should NOT re-ask "зачем" — read it from history if found, otherwise fall back to draft mode.
- **Marker version ≥ 2 (future client)** → run `brain-project-init` with `mode=migration`. Tell the user: "Маркер написан более новой версией Symbiosis Brain. Запускаю миграцию".
- **Marker scope ≠ frontmatter scope (drift)** → vault wins. Use frontmatter scope. Tell the user once: "Маркер CLAUDE.md устарел (`<old>` → `<new>`), исправить?". Apply on yes.

### Step 6: Brief summary

Confirm context briefly, without profile details or search logs:
- Resuming → goal, current decision and next step in 1–2 lines.
- No topic → name the loaded project only.
- New task → name the context and answer directly. Skip unrelated history.
- Required source failed → report what failed, what was verified and what remains unknown. Never imply full recall from fallback.

After a successful Brain bootstrap and vault check, if the `brain_status` schema supports `bootstrap`, call it with `{"bootstrap": true}`. If it returns an `Update notice:` line, tell the user the version and official guide link in one short line. Do not infer a notice from ordinary status, an offline or stale result, or a guide that is not ready. Skip this optional check on older servers or on error. Do not install anything unless the user asks.

Do NOT dump all loaded content.

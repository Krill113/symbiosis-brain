---
name: brain-project-init
description: >
  Onboard a new project scope into Symbiosis Brain. Creates the project card
  in vault, appends a row to scope-taxonomy.md, and writes a marker into
  <project>/CLAUDE.md. Triggered by brain-init skill — never invoke directly.
  Three modes: full (default), recovery (card lost), migration (marker version >= 2).
---

# Brain Project Init — Onboarding

## Client compatibility

Names such as `brain_write`, `brain_search`, and `brain_sync` below are logical
Brain operation names. Use the actual exposed tool with the matching operation;
the MCP prefix differs by client. Preserve every onboarding, lock, recovery, and
idempotency step.

### Codex

Use native skill invocation when this skill is exposed by the host. Otherwise
resolve the canonical root with `symbiosis-brain resources --skills` (or the
host-supported `$CODEX_HOME/skills`), read its canonical `SKILL.md`, and execute
the original ritual rather than inventing a `Skill` tool. For lock and scope
commands, prefer the installed `brain-cli`; if unavailable, use the current
interpreter as `"<absolute current interpreter>" -m symbiosis_brain.scope_cli`. Do not use
`uv run --directory` for a wheel-only install. Prefer explicit
`SYMBIOSIS_BRAIN_VAULT` and `SYMBIOSIS_BRAIN_TOOLS`.

### OpenCode

The package `skillsDir` is registered through `skills.paths`; invoke this skill
natively or read its canonical `SKILL.md` from that resource and execute the
original ritual. Use `SYMBIOSIS_BRAIN_OPENCODE_PYTHON -m
symbiosis_brain.scope_cli` for lock and scope commands, with
`SYMBIOSIS_BRAIN_OPENCODE_VAULT` and `SYMBIOSIS_BRAIN_OPENCODE_TOOLS` for paths.
Do not use `uv run --directory`.

### Claude Code (default)

Keep the existing Claude behavior below unchanged, including its Bash, `uv`,
MCP, and Edit-tool paths.

## When to use

NEVER call this directly. It is invoked by `brain-init` Step 3 (including shared folders), Step 3.1 or Step 5 (migration / recovery). User-typed `/brain-project-init`
is allowed only for explicit re-onboarding.

## Inputs

The invoking skill or user passes:
- `scope` — required (already normalized).
- `project_path` — the verified project directory, never the shared root for a child task. For memory-only onboarding omit the path: use the same lock, card, taxonomy and sync, but skip Step 5 and report only the card. On lock contention check for the matching card instead of a marker; never overwrite a conflicting card.
- `mode` — `full` (default) | `recovery` | `migration`.
- `umbrella` — optional, pre-filled in recovery/migration.

## Procedure

### Step 1: Acquire lock

**Native clients:**

- **Codex:** run `brain-cli acquire-onboard-lock "$SCOPE" --timeout-s 120`.
  If unavailable, run `"<absolute current interpreter>" -m
  symbiosis_brain.scope_cli acquire-onboard-lock "$SCOPE" --timeout-s 120`.
- **OpenCode:** run `"$SYMBIOSIS_BRAIN_OPENCODE_PYTHON" -m
  symbiosis_brain.scope_cli acquire-onboard-lock "$SCOPE" --timeout-s 120`.

**Claude Code default:**

Run via Bash with **120s** timeout (onboarding can be slow on large vaults):

```bash
uv run --directory <symbiosis-brain-tools-path> brain-cli acquire-onboard-lock "$SCOPE" --timeout-s 120
```

(Fallback if `brain-cli` not on PATH: `uv run --directory <path> python -m symbiosis_brain.scope_cli acquire-onboard-lock "$SCOPE" --timeout-s 120`.)

Exit codes:
- `0` — got the lock, proceed.
- `1` — busy (another session is onboarding). See "busy" path below.
- `2` — lockdir unwritable (filesystem error). Tell the user: "Не могу создать lockfile в `<temp>/symbiosis-brain-onboard-<scope>.lock` — проверь права на запись в TEMP. Онбординг отложен." Exit silently.

**Busy path (exit 1):**
- Wait 5 seconds: `sleep 5`.
- Memory-only: check the card and registry row for this scope; both must match to count as complete. With a folder, re-run `brain-cli scope-resolve "$PROJECT_PATH"` and check its marker matches this scope. If complete, return without writing.
- Otherwise: tell the user "Параллельная сессия делает онбординг этого scope, ждём", then sleep 10 more, then re-check. After two failed waits — give up: emit one warning line and exit. Do not double-onboard.

### Step 2: Ask the user (mode=full only)

Skip this step if `mode=recovery` (we already have answers in CLAUDE.md marker / dead vault history) or `mode=migration` (we're upgrading marker, content unchanged).

**Shared folder:** Register the new activity yourself when permitted. Its absence from the registry is expected. Use the user's goal as the purpose, default to standalone with no known dependencies and go straight to Step 3. Example: “maintain my budget spreadsheet” is enough to register `home-budget`; no questions about project roles.

**Other projects only:** Ask for missing information, in plain language. Start with the purpose. Ask about a parent project or dependencies only when they affect the work. Use known answers; never require the user to know Brain terminology.

If user says "пропусти" / "потом" / "skip" / explicitly defers — switch to draft mode:
- Whyless artifacts: `## Зачем\n\nTODO`.
- If using a folder, the marker gets `status=draft`.
- Taxonomy row gets `<TODO: описание>` placeholder.

### Step 3: Create vault project card

This is a create. On a conflict, inspect the existing note and only proceed if it is the intended one. Do not retry as replace.

Use `brain_write` with **Markdown body only**. Never put YAML frontmatter in the body.
Example for a memory-only activity (substitute the actual scope, activity title or
project name, and a one-line gist in the user's words):

```python
brain_write(
    path="home-budget/home-budget.md",
    title="Home budget",
    gist="Maintain my monthly budget spreadsheet",
    note_type="project",
    scope="home-budget",
    tags=["bootstrap"],
    project_role="standalone",
    body="## Зачем\n\nMaintain my monthly budget spreadsheet.\n\n## Связи\n",
)
```

Keep both headings. Use `TODO` for a draft purpose. Describe known relationships
under `## Связи` and pass them as structured arguments: `umbrella` (parent scope),
`dependencies` (scopes used) and `dependents` (scopes using this project). Omit
unknown fields. Set `project_role` to `standalone` by default, `shared-library`
or `consumer` as appropriate. It writes the card's `role`; the tool argument
`role` identifies the writer only. For updates use `brain_patch`: omitted fields
stay unchanged, an empty string or empty list clears the corresponding field.

In `mode=recovery`: try `brain_search` for the same scope first. If a previous draft exists, merge `## Зачем` / `## Связи` instead of overwriting.

### Step 4: Append row to scope-taxonomy

Register memory-only activities here too, so another chat can find them without a marker. After inserting or verifying the row, memory-only activities go directly to Step 6.

**Native clients:** use the actual native file-edit capability for the targeted
table insertion below; do not issue a fake `Edit` tool call. Claude Code keeps
the original Edit behavior.

Read `vault/reference/scope-taxonomy.md`. Find the `## Whitelist` table. If a row already starts with `` | `<scope>` `` → leave it (idempotent, no duplicate). Otherwise, append a row matching the existing column layout:

```
| `<scope>` | <kind> | <one-line purpose> | [[<scope>/<scope>]] |
```

`<kind>` defaults to `product`; use `umbrella-member` if `umbrella` is set, `umbrella` if this scope is itself a parent. Use Edit tool — DO NOT call `brain_write` (that creates new note). Insert the new row alphabetically, before the `## Антипаттерны` heading.

### Step 5: Append marker to <project>/CLAUDE.md

For memory-only activities skip Step 5 entirely: no folder, no marker. Continue with sync and lock release.

**Native clients:** use the actual native file-edit capability to read, create,
or append the marker; do not issue a fake `Edit` tool call. Claude Code keeps the
original Read/Edit behavior.

Read `<project_path>/CLAUDE.md` (or create with `# <ProjectName>\n` header if absent — never overwrite existing content).

If file already contains a `<!-- symbiosis-brain v` marker → exit (idempotent). Otherwise append at EOF with one blank line separator:

```

<!-- symbiosis-brain v1: scope=<scope>, umbrella=<umbrella>, status=<status?> -->
```

`umbrella` and `status` fields are omitted entirely when null (no `, umbrella=` segment, no `, status=` segment).

### Step 6: Sync

Call `brain_sync` to refresh the SQLite index for the new card.

### Step 7: Release lock

**Native clients:**

- **Codex:** run `brain-cli release-onboard-lock "$SCOPE"`. If unavailable, run
  `"<absolute current interpreter>" -m symbiosis_brain.scope_cli
  release-onboard-lock "$SCOPE"`.
- **OpenCode:** run `"$SYMBIOSIS_BRAIN_OPENCODE_PYTHON" -m
  symbiosis_brain.scope_cli release-onboard-lock "$SCOPE"`.

**Claude Code default:**

Run via Bash:
```bash
uv run --directory <symbiosis-brain-tools-path> brain-cli release-onboard-lock "$SCOPE"
```

Always run this — even on errors. Use a `trap`-equivalent: wrap Steps 3-6 such that lock is released on any exit path.

### Step 8: Brief confirmation

For memory-only onboarding confirm the card and scope, not a marker. Otherwise:

Single line:
> ✓ Scope `<scope>` зарегистрирован. Карточка [[<scope>/<scope>]], маркер в CLAUDE.md.

In draft mode:
> ✓ Scope `<scope>` зарегистрирован в режиме draft. Дополни `## Зачем` в [[<scope>/<scope>]] когда руки дойдут.

Do NOT continue dialogue. Control returns to brain-init.

## Idempotency

The skill is safe to re-run:
- Lock prevents concurrent invocations.
- Each artifact write checks for existing content first.
- `brain_sync` is naturally idempotent.

## Error recovery

If Step 3, 4, 5, or 6 fails, the lock MUST still be released (Step 7). The skill is allowed to leave partial state — re-running with the same scope picks up where it left off because each step is idempotent.

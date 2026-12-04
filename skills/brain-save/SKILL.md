---
name: brain-save
description: >
  Save knowledge to Symbiosis Brain with quality gates and deduplication. Use when you've
  learned something important — decisions, patterns, mistakes, user preferences, research
  findings. Also use when the user asks to remember something. SHOULD trigger proactively
  after significant work, not only when explicitly asked.
  MUST also trigger at session end or after completing large multi-step tasks —
  does a quick retrospective self-scan for dead ends, workflow improvements,
  and missed user signals before saving.
---

# Brain Save — Knowledge Preservation

## Client compatibility

Names such as `brain_search`, `brain_write`, and `brain_patch` below are logical
Brain operation names. Use the actual exposed tool with the matching operation;
the MCP prefix differs by client. Do not replace the retrospective, deduplication,
save, handoff, or autolearn ritual with an MCP-only shortcut.

### Codex

Use native skill invocation for `brain-autolearn` when available. Otherwise
resolve the installed canonical skill root with `symbiosis-brain resources
--skills` (a host may also expose it under `$CODEX_HOME/skills`), read its
canonical `SKILL.md`, and execute the original ritual. Never invent a `Skill`
tool. Prefer explicit `SYMBIOSIS_BRAIN_VAULT` and `SYMBIOSIS_BRAIN_TOOLS`.

### OpenCode

The package `skillsDir` is registered through `skills.paths`; invoke
`brain-autolearn` natively, or read its canonical `SKILL.md` from that resource
and execute the original ritual. Prefer `SYMBIOSIS_BRAIN_OPENCODE_VAULT`,
`SYMBIOSIS_BRAIN_OPENCODE_TOOLS`, and `SYMBIOSIS_BRAIN_OPENCODE_PYTHON`.

### Claude Code (default)

Keep the existing Claude behavior below unchanged, including its skill invocation,
MCP tools, environment, and MEMORY.md fallback.

## When to use

Trigger proactively (don't wait for the user to ask) when:
- User corrected your approach or pointed out an error
- Debugging completed and root cause was found
- An architectural or design decision was made
- A non-trivial bug or gotcha was discovered
- A brainstorming session produced actionable decisions
- Expert information was received from a third party
- The user explicitly asks to remember something
- **Session ending** or a large multi-step task just completed (see Step 0)

## Procedure

### Step 0: Retrospective (session end / large task completed)

If triggered at session end or after a multi-step task — do a quick self-scan before Step 1:

- **Dead ends / wasted effort?** Wrong path tried, unnecessary retries → save as `mistake`
- **Workflow improvement?** Subagent strategy that worked, better tool usage → save as `pattern`
- **Implicit user signals missed?** User rephrased, showed frustration, had to redirect → save as `user`
- **Tool/API surprise?** Unexpected behavior worth remembering → save as `pattern`
- **Insights worth keeping?** Brainstormed ideas, third-party suggestions, design alternatives, project ideas — anything useful for future work that isn't an error → save as `decision` / `pattern` / `wiki` / `research` (pick by content type)
- **Routing gap?** Did I pick the wrong tool and get corrected, repeat a tool choice manually, or use a tool for a recurring intent that has no route? → if the trigger is concrete, recurring, and narrow (distinctive token, no barewords — like the symbol-token rule), draft a route and append it to `$SYMBIOSIS_BRAIN_VAULT/tool-routing.local.json` (bare array, merge by `id`; out-of-the-box — never ask the user to hand-edit JSON), then tell the user "added route X because Y; revert via `{"id": "X", "disabled": true}`. Unsure → don't add (precision-first).
- **Session-close / parallel-session handoff?** Triggers: explicit "закрываем" / "запомни на чём остановились" / "продолжим в другом окне", or context > 70% after substantive work, or before starting parallel session in another window → update `## Handoff YYYY-MM-DD` section in `<scope>/<scope>.md (legacy fallback: projects/<scope>.md)` with 4 bullets: shipped / WIP / parked / next-step. Use `brain_append(section="Handoff YYYY-MM-DD", create_if_missing=true)` with a new labelled block of shipped / WIP / parked / next-step bullets. Same-day re-trigger → append another labelled block to the existing section; never overwrite earlier blocks or their signatures. A new date creates a new section. **After the handoff section is written**, invoke `brain_rotate_handoffs(scope=<current_scope>)` — tool автоматически переносит handoff'ы старше inline-window (2 distinct dates) в `archive/handoffs/<scope>-<date>[-<slug>].md`, no-op если ротировать нечего. Если `sections_archived > 0` — кратко сообщи пользователю «архивировано N handoff'ов». Не вызывай с `scope=None` (это для maintenance, не для brain-save).

**After the scan above, invoke skill `brain-autolearn`** — repeated mistakes and repeated actions → action rules / scripts / skills / proposals, owner kept in the loop. It records its own findings through its own procedure — keep them out of this retrospective. On a clean session it must end in seconds with "nothing".

**Field checks (at session close only, after `brain-autolearn` returns).** On a wrap-up `/brain-save`, resolve the configured vault and use its `global/files/reminders/field-checks/` directory directly. Missing directory or `PAUSED` marker: skip silently. Never read checks at startup, on a mid-task save, or before the observed work. Do not copy open questions into indexed notes or handoffs.

- From this session's actual work, identify the tools or workflows used. Inspect only `open/<subject>/*.md` for those subjects, across project boundaries. Skip the registration session, mentions, rehearsals and nonmatching operations. No qualifying case: no write or message.
- For a qualifying case, append a dated observation with a stable episode reference, what happened, evidence, effect (helped / harmed / no observed difference / inconclusive), and next step. Compare actual actions, not promises. Report the finding to the owner, including positive results. Leave inconclusive checks open; otherwise move the updated file to `closed/<subject>/` without overwriting. Do not count one episode twice or claim a failed write succeeded. Only actionable follow-ups go in the tool backlog.
- Only after handling another eligible check, inspect `open/field-checks/` for a check of this mechanism itself. It cannot trigger itself or turn a rehearsal into field evidence.
- To register a future check, create one Markdown file under `open/<subject>/` with the change, origin episode, observable occasion and question. Use a stable tool or workflow name; reuse an existing equivalent check. Explicit opt-in creates the directory. Once enabled, register unresolved real-use questions proactively when relevant, without opening unrelated checks. Use filesystem tools, not Brain note APIs.

Most sessions produce 0 findings. Don't force it. If nothing stands out — skip to end.
Each finding that passes the scan goes through Steps 1–7 as usual.

### Step 1: Quality gate

Ask yourself: **"Is this needed in a FUTURE session? Can it be easily derived from code, git, or docs?"**

- If NO to the first or YES to the second → don't save. Stop here.
- Save: decisions with reasoning, patterns, mistakes/gotchas, user preferences, research findings, cross-project relationships.
- If the owner names a condition or consequence that drove a decision, keep that detail. Do not invent an unstated reason.
- Don't save: file structure (read code), task progress (use tasks), git history (use git log), anything already in CLAUDE.md.

### Step 2: Deduplication check — BLOCKING

**STOP before `brain_write`.** Run `brain_search` with the topic keywords. This is not optional and not a courtesy — duplicate notes degrade graph queries and split context across files.

Decision tree:

- **Existing note covers >60% of the same topic** → `brain_patch` or `brain_append` to update it. Do NOT create a new file.
- **Related but distinct note exists** → create new, but the new note MUST `[[link]]` to the existing one (graph-connectedness gate, see Step 4).
- **Nothing close** → continue.

**Common failure mode:** under flow pressure ("я уже знаю что писать"), this step gets skipped. Don't skip. The cost of a 2-second `brain_search` is far below the cost of a duplicate that fragments knowledge.

If you're saving in a session where you already searched on the same topic in Step 1 of `brain-recall` — that result counts; you don't need to re-search.

**If the `brain_write` response contains a `[dedup]` line** — read the notes it names and decide
whether they should be merged, BEFORE writing the next one.

**A missing `[dedup]` line does not cancel Step 2.** The signal is narrow: it requires the candidate
to surface in both halves of the search, it is silent when the vector index is cold or disabled, and
it is silent on a rephrasing that shares no words. "No duplicate was found" is not "there is no
duplicate".

### Step 3: Determine metadata

- **type:** `decision` (choice with reasoning), `pattern` (recurring approach), `mistake` (bug + fix), `research` (investigation findings), `user` (preferences), `project` (facts/context), `reference` (external pointers)
- **scope:** project name (e.g. `beta`, `alpha`, `widgetcompare`) for project-specific knowledge. `global` for cross-project knowledge.
- **tags:** 2-5 keywords
- **valid_from:** today's date. Always set.
- **provenance:** if the information came from a specific person or source, note it. Format: "Source: [who] told [what] during [context]"

### Step 4: Wiki-links

Include minimum 2 `[[entity]]` references to existing entities in the vault. Isolated notes are useless — they won't appear in graph traversal.

### Step 4.5: Write gist field

Сформируй `gist:` — 1 строка, ≤80 символов, отвечает на «зачем эта заметка существует».

**Правила:**
- Не дублируй title.
- Не пиши «что лежит» (содержательный gist) — пиши «что эта заметка позволяет» (функциональный gist).
- Если оставил пустым — `brain_write` вернёт warning. Используется для mid-conversation recall.

**Шаблоны по типам:**

| Тип | Что писать в gist |
|---|---|
| `project` | Что за проект, чем отличается (не roadmap) |
| `decision` | Что решили + ключевая причина |
| `pattern` | Когда применять + что даёт |
| `mistake` | Что пошло не так + почему помнить |
| `research` | Что искали + основной вывод |
| `feedback` | Что заметил пользователь + что менять |
| `user` | Какой принцип/профиль (1 фраза) |
| `wiki` | Что узнаёт читатель |
| `reference` | Куда смотреть и зачем |

Передай в `brain_write` параметр `gist`:

```
brain_write(path=..., title=..., body=..., gist="...", ...)
```

### Step 5: Apply depth rules

- **Global scope** → brief: what it is, why it matters, what it connects to. Enough to REMEMBER and know WHERE to look.
- **Project scope** → detailed: specific decisions, architecture, nuances. But only what can't be learned from reading the code.

### Step 6: Save

Use `brain_write` to create a new note. On conflict inspect the existing note; prefer `brain_patch` or `brain_append` for updates. For an authorized full rewrite, verify that the active endpoint advertises `mode=replace` and `expected_revision`; verify again after reconnect. If unverified, do not send replacement parameters even if another endpoint supported them. Read `view=raw` through all pages at one revision, then send the complete new body and that revision as `expected_revision`. On `WRITE_COMMITTED_REPAIR_NEEDED` or a lost response, stop in Step 7 terminal triage; inspect disk, log and indexes (see `docs/guarded-note-operations.md`). For handoff updates, use `brain_append` as described in Step 0; preserve all previous blocks and server-added signatures. Writing tools accept optional `model` and `role` (lead/colleague/subagent); adapter-supplied model wins, self-report is only a fallback, otherwise the server records `unknown`.

### Step 7: Confirm + closure

**Terminal triage:** On `WRITE_COMMITTED_REPAIR_NEEDED` or any unknown outcome (lost response, timeout, or interruption), do not claim success or perform follow-up mutations. Pause and inspect disk, log and indexes; report the known or unknown outcome and stop. Apply the following closure only after a confirmed successful response.

Output 1 line: what was saved and where. Example: "Saved: decision about X → decisions/x-approach.md".

**Only after confirmed supersession of a distinct predecessor:**
- Set `valid_to` on that predecessor via `brain_patch`, never on the newly saved note. Never retire an in-place replacement; compare canonical note identity (not raw path spelling) and skip if the two identities cannot be distinguished.
- If you need to RENAME or DELETE an existing note (not just supersede via valid_to), use `brain_rename` or `brain_delete` MCP tools — never raw Edit on the file. Direct file edits leave inbound `[[old]]` references stale, which is the dominant source of vault broken-links. `brain_rename` rewrites inbound refs atomically; `brain_delete` (mode=safe) refuses if inbound refs exist, so you don't accidentally orphan callers.

### MCP fallback

**Native clients:** if `brain_write` is unavailable, write only to
`<resolved-vault>/MEMORY.md`, and only when the resolved vault is known and
writable. Otherwise report the knowledge as unsaved and stop; do not guess a
memory path.

**Claude Code default:** the original auto-memory fallback remains:

If `brain_write` is unavailable, save to auto-memory (MEMORY.md) with a note:
"[Temporary — migrate to Symbiosis Brain when available]"

### Dogfooding

If you notice friction, bugs, or improvement ideas while using Symbiosis Brain,
append them to the current project's existing backlog note via `brain_append`. If no backlog note exists, report the observations to the user instead. Don't force analysis — just note real observations.

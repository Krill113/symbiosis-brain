---
name: brain-save
description: >
  Save knowledge to Symbiosis Brain with quality gates and deduplication. Use when you've
  learned something important — decisions, patterns, mistakes, user preferences, research
  findings. Also use when the user asks to remember something or to check whether a change
  helped the next time a tool or workflow is actually used, or to show, change, pause,
  resume, or stop an existing field check. SHOULD trigger proactively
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

### Hermes Agent (personal profile)

Use `skill_view(name="sb:brain-autolearn")` and the same `sb:` prefix for other
Brain skills. Read bundled supporting files through `skill_view`, for example
`name="sb:brain-save", file_path="reminders/run.md"`. In messaging, use only
verified Brain tools and the confirmed activity from `sb:brain-init`, never the
gateway folder. Clarify an ambiguous destination before writing. Leave work
requiring local files for a trusted local session. Do not duplicate the save in
native memory or edit the packaged skills. A closed chat cannot run this ritual.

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
- User corrected your approach or pointed out an error. Save confirmed lasting corrections now, not just in the inbox.
- Debugging completed and root cause was found
- An architectural or design decision was made
- A non-trivial bug or gotcha was discovered
- A brainstorming session produced actionable decisions
- Expert information was received from a third party
- The user explicitly asks to remember something
- **Session ending** or a large multi-step task just completed (see Step 0)

## Procedure

Respect the user's boundaries for each activity. A request to keep a topic in this chat excludes it from notes, preferences and handoffs, even at wrap-up. Do not extend that restriction to unrelated work.

In a mixed session, route each finding to the activity it belongs to, not the launch folder or last topic. Resolve uncertain ownership with `brain-init` Step 3 before writing. Match the note path and explicit `scope` (e.g. `shopping/decisions/delivery.md` → `shopping`). Reserve `global` for genuinely shared knowledge. If two activities rely on one decision, keep it with the activity that owns it and link from the other where permitted. Apply the handoff and rotation rule below per scope with work to resume, using that scope as `<current_scope>`. Link shared dependencies instead of copying private details across projects.

Before sending a changed decision, check the actual `brain_patch` arguments:
- `replacement`: current rule, exceptions, evidence, then why the old rule existed.
- `gist`: quote the exact requirement with its conditions, or name the question the note answers. Do not paraphrase instructions.

For new and updated notes, keep credential values (passwords, tokens, private keys, recovery codes) out of gists, titles and handoffs, even when asked to remember them. Name what the access is for, without inventing a storage policy.

For a separate related note, put `See [[existing-note]]` in the new body. Create it before linking back.

**Field-check requests.** When the user asks to arrange, inspect, change, pause,
resume, or stop a check of future real use, read
[`reminders/authoring.md`](reminders/authoring.md) relative to this installed
skill and follow it. This is separate from saving knowledge or ending a session.
Do not turn schedule-only requests into field checks. If the resource or
registered vault is unavailable, say so instead of promising a check.

### Step 0: Retrospective (session end / large task completed)

If triggered at session end or after a multi-step task — do a quick self-scan before Step 1:

- **Dead ends / wasted effort?** Wrong path tried, unnecessary retries → save as `mistake`
- **Workflow improvement?** Subagent strategy that worked, better tool usage → save as `pattern`
- **Implicit user signals missed?** User rephrased, showed frustration, had to redirect → save as `user`
- **Tool/API surprise?** Unexpected behavior worth remembering → save as `pattern`
- **Insights worth keeping?** Brainstormed ideas, third-party suggestions, design alternatives, project ideas — anything useful for future work that isn't an error → save as `decision` / `pattern` / `wiki` / `research` (pick by content type)
- **Routing gap?** Did I pick the wrong tool and get corrected, repeat a tool choice manually, or use a tool for a recurring intent that has no route? → if the trigger is concrete, recurring, and narrow (distinctive token, no barewords — like the symbol-token rule), draft a route and append it to `$SYMBIOSIS_BRAIN_VAULT/tool-routing.local.json` (bare array, merge by `id`; out-of-the-box — never ask the user to hand-edit JSON), then tell the user "added route X because Y; revert via `{"id": "X", "disabled": true}`. Unsure → don't add (precision-first).
- **Session-close / parallel-session handoff?** Triggers: explicit "закрываем" / "запомни на чём остановились" / "продолжим в другом окне", or context > 70% after substantive work, or before starting parallel session in another window → update `## Handoff YYYY-MM-DD` section in `<scope>/<scope>.md (legacy fallback: projects/<scope>.md)` with 4 bullets: shipped / WIP / parked / next-step. Use `brain_append(section="Handoff YYYY-MM-DD", create_if_missing=true)` with a new labelled block of shipped / WIP / parked / next-step bullets. Same-day re-trigger → append another labelled block to the existing section; never overwrite earlier blocks or their signatures. A new date creates a new section. **After the handoff section is written**, invoke `brain_rotate_handoffs(scope=<current_scope>)` — tool автоматически переносит handoff'ы старше inline-window (2 distinct dates) в `archive/handoffs/<scope>-<date>[-<slug>].md`, no-op если ротировать нечего. Если `sections_archived > 0` — кратко сообщи пользователю «архивировано N handoff'ов». Не вызывай с `scope=None` (это для maintenance, не для brain-save).

**After the scan above, invoke skill `brain-autolearn`**. It handles repetition and automation. Include any confirmed corrections it returns in this save (Steps 1–7), once. Skip those already reflected in the applicable note.

**Optional search feedback — explicit wrap-up only.** When the user ends the session, report an unrated hit only if there is evidence. Copy REF from its original `[ref:...]` label. Use `brain_status(feedback="used:REF")` if it changed a decision, `stale:REF` for verified superseded advice or `wrong:REF` for verified wrong conditions. Reading alone or a model suggestion is not evidence. If unsure, skip it. Never ask the user to rate hits.

**Field checks — explicit wrap-up only.** Before the early exit below, follow
[`reminders/run.md`](reminders/run.md) once if the user is ending this session.
A targeted save, task completion with more work planned, compaction, or handoff
while work continues is not a wrap-up. Do not open cards in those cases.

Most sessions produce 0 findings. Don't force it. If nothing stands out — skip to end.
Each finding that passes the scan goes through Steps 1–7 as usual.

### Step 1: Quality gate

Correct outdated guidance even if the answer is documented elsewhere. For new experience, ask:
- What would the next agent miss from the available sources alone?
- What would change their decision in a similar task?
- When would applying this lesson be wrong?

Keep the takeaway, its known basis and where it applies. For important choices, include the goal, the owner's reasons and corrections, what changed the choice, what worked or failed and how it was checked. Separate evidence from guesses. Never invent reasons or turn one example into a rule.

Example: “We hired a van because the piano didn't fit in the car. Check the item's size before choosing transport.” Not “Always hire a van.”

- Save: decisions with reasoning, patterns, mistakes/gotchas, user preferences, research findings, relationships across tasks or projects.
- Skip what future sessions won't need or can easily recover from sources (code, git, docs, CLAUDE.md). Keep task progress in tasks.

### Step 2: Deduplication check — BLOCKING

**Before `brain_write`, search each subject with `brain_search(mode="gist")`.** Reuse equivalent results from this session. `brain_read` likely matches; the default read omits the gist.

- If the user later clarifies the purpose or a lasting dependency, update the existing scope card only if it changes future work. Read it first, then `brain_patch` the relevant passage (and gist if needed). Don't repeat onboarding, infer a permanent rule from one example or copy the conversation.
- Same question and context → update the existing note. Match by goal and conditions, not by folder. Keep the decision, reasons, limits and evidence together. Use sections for details.
- Independently changing or expiring instruction → find or create its own linked note, not a paragraph in an overview. Elsewhere link without copying the instruction, even in the gist.

**Updating:** Use `brain_append` only if the existing answer stays accurate. Otherwise revise the advice itself. Lead with what applies now, keeping valid exceptions and reasons. A past example tells you what happened, not what is required now. Keep superseded advice only as clearly marked history.

Check the title, opening, rest of the body and `gist` for conflicting advice. Preserve incoming links. For handoffs follow Step 0 instead.

If `brain_write` returns `[dedup]`, read the named notes and decide whether to merge BEFORE writing another. No warning does not rule out duplicates or replace Step 2.

### Step 3: Determine metadata

- **type:** `decision` (choice with reasoning), `pattern` (recurring approach), `mistake` (bug + fix), `research` (investigation findings), `user` (preferences), `project` (facts/context), `reference` (external pointers)
- **scope:** project name (e.g. `beta`, `alpha`, `widgetcompare`) for project-specific knowledge. `global` for cross-project knowledge.
- **tags:** 2-5 keywords
- **valid_from:** today's date. Always set.
- **provenance:** if the information came from a specific person or source, note it. Format: "Source: [who] told [what] during [context]"

### Step 4: Wiki-links

Explain the connection with `[[links]]` to relevant, accessible notes. Never invent a relationship to meet a quota.

### Step 4.5: Write gist field

Сформируй `gist:` — 1 строка, ≤80 символов, отвечает на «зачем эта заметка существует».

**Правила:**
- Не дублируй title.
- Say when the note helps and what to check. If a condition or correction won't fit, name the question instead of giving incomplete advice.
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

- **Global scope** → brief: what it is, why it matters, what it connects to and where to look.
- **Project scope** → include the details needed to act: relevant constraints, dependencies and exceptions.

Use an example if it clarifies a limit. If a detail needs rechecking, point to the relevant part of an accessible source instead of copying it.

### Step 6: Save

Use `brain_write` for new notes. On conflict inspect the existing note; return to Step 2.

For an authorized full rewrite, verify that the active endpoint advertises `mode=replace` and `expected_revision`; verify again after reconnect. If unverified, do not send replacement parameters even if another endpoint supported them. Read `view=raw` through all pages at one revision, then send the complete new body and that revision as `expected_revision`. On `WRITE_COMMITTED_REPAIR_NEEDED` or a lost response, stop in Step 7 terminal triage; inspect disk, log and indexes (see `docs/guarded-note-operations.md`). For handoff updates, use `brain_append` as described in Step 0; preserve all previous blocks and server-added signatures. Writing tools accept optional `model` and `role` (lead/colleague/subagent); adapter-supplied model wins, self-report is only a fallback, otherwise the server records `unknown`.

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

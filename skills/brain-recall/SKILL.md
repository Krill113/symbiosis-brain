---
name: brain-recall
description: >
  Use when the user refers to past work or a significant choice could depend on
  past decisions, corrections or dependencies, including across projects. Also
  before the first Edit/Write in a new file or scope, grep across >3 files or a
  subtree, or first use of an API/library this session; on bugs or unexpected
  behavior, subagent errors or contradicted hypotheses. Trigger silently.
---

# Brain Recall — Apply past experience

Use memory to decide what to do or check, not just what to mention.

## When to use

- Before a significant choice, including during discussion or when the task changes.
- When the user points to earlier work («как обсуждали», «как раньше», «помнишь»).
- Before cross-project brainstorming, debugging or implementation.
- Before the first Edit/Write in a new file or scope, grep across >3 files or a whole subtree, or first use of an API/library this session: check for patterns and pitfalls.
- On a bug or unexpected behavior, check similar fixes before forming a hypothesis. After a subagent error or a contradicted hypothesis, look for a documented mistake.

## Procedure

1. **Identify the goal.** What should this action achieve or preserve? What depends on the part that will change?
2. **Start with what you have.** Use the conversation and any `[memory: …]` or `[recall: …]` hints. A hint points to a source, not a verdict. If you know the relevant note, use `brain_read` directly. If the change affects a linked dependency, read that note. Give the specific action and success check, not just the link.
3. **Search for gaps.** Use `brain_search` for the goal, keeping distinctive names. If a dependency could change the decision and the first results don't cover it, also search for the consequence: what relies on the detail about to change? Use the relevant project's `scope`, not necessarily the launch folder. In a shared folder, when the topic changes or resumes, match the goal to an existing card or handoff. Treat automatic hints as leads, not a scope switch. If the task is new or ambiguous, use `brain-init` Step 3 for the task. For shared experience, search across allowed projects. Check disputed decisions for later corrections. Narrow long lists; use `brain_context` only for unclear relationships across projects.
4. **Check applicability.** Read the relevant passages (usually 2–3 notes or fewer, ~5K tokens). What made the earlier approach work or fail? Check later corrections and verify conditions that may have changed. Treat stale notes as unreliable; mention the caveat if used.
5. **Apply the result.** Reuse the method if the conditions match, adapt it if they differ, or leave it out. Past approval is not permission now. If a missing fact changes the outcome and you cannot verify it, ask a focused question.

Stop looking when more information would not change the choice, action or check. Do not research routine details or report empty searches. Mention only what matters to the user.

For `READ_TOO_LARGE`, use `view=outline` to choose relevant headings, then `view=section` to read only those sections. For more of a section, repeat `path`, `view`, and the original selector (`section` or `heading_offset` with `expected_revision`), passing `next_position` unchanged as `position`. An oversized result is not a missing note.

Delegate routine, self-contained searches when useful. Ask a specific question and request only conclusions and sources.

## Claude Code pre-action hints

`hooks/brain-pre-action-trigger.sh` derives queries from tool arguments, which may omit the goal. Configure matchers and Bash commands in `~/.claude/symbiosis-brain-pre-action.json`; disable with `SYMBIOSIS_BRAIN_PRE_ACTION_DISABLED=1`.

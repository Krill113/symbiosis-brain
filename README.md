# Symbiosis Brain

**What if your AI assistant got better at working with you every day?**

A new conversation shouldn’t feel like starting over.

Symbiosis Brain gives your AI agent a lasting memory of your work together. Over time, it becomes more like a personal assistant who understands what you’re doing, why you’re doing it, and how you like things done.

## What changes in practice?

- 🧠 **It gets to know you.** Your assistant remembers your preferences, your project goals, and the reasons behind your decisions.
- ⏱️ **Less time explaining, more time doing.** Short hints help your agent pick up where you left off. You can spend less of your usage allowance piecing together old conversations.
- 💡 **It remembers when it matters.** While your agent works, Brain can point it to a past mistake, a solution that worked, or the right tool for the job. You don’t have to ask it to look.
- 📈 **It learns from experience.** If a mistake keeps coming up, your agent can suggest a rule to prevent it. If a task becomes routine, it can offer to automate it.
- 🔒 **Your memory stays yours.** Your notes live on your computer. You can read them, edit them, and keep using them if you change agents or AI models.

*Your agent learns to work better with you. The AI model itself doesn’t need retraining.*

**Works with Claude Code, OpenCode, and Codex.**

[Get started](#get-started) · [See how it learns](#how-your-agent-learns)

![Claude Code, Codex, and OpenCode as original cartoon characters wearing matching brain hats.](docs/images/brain-hats.svg)

## What that looks like

### A mistake you only have to explain once

> **Last month:** Your assistant counted a few orders twice. You spotted the problem: the spreadsheet has one row per item, not one row per order. Your assistant saved the fix.
>
> **Today, in a new chat:** “How many orders did we get this month?”
>
> As your assistant works on the spreadsheet, Brain brings up the earlier correction. Your assistant checks the columns and counts each order number once, even when the order contains several items.

You asked for a number. You didn’t have to remember the spreadsheet quirk or dig up last month’s chat.

### A weekly update that gets easier to write

> **This week:** You say, “Put the decisions first in my weekly update.”
>
> **Next week:** Your assistant opens the draft with the decisions, without a reminder.
>
> **A few weeks later:** It notices it keeps pulling completed tasks from the same checklist. It suggests a small script to gather them. Next time, it can use that script and draft the update for you to review.

![A real memory graph alongside an example preference: put decisions first in weekly updates.](docs/images/memory-in-practice.png)

*Left: a real Brain memory in Obsidian. Each dot is a note, and the lines connect related notes. Right: an example of a preference your assistant could remember for next week.*

## How your agent learns

**From your corrections.** Your agent can save what went wrong, what worked instead, and why. When a similar task comes up, Brain can bring back the lesson. If the mistake repeats, your agent can propose a rule and check it against a similar case where it shouldn’t apply.

**From work that already goes well.** Your agent looks for a helper it can reuse first. If the steps are predictable, it can write a small **script** to do them. If they need judgment, it can draft a **skill** — instructions for handling that kind of task. Brain can point your agent back to the helper when it’s useful again.

Your agent tells you about small, reversible helpers it makes. New skills are installed only after you approve them. Bigger changes start as a proposal.

### Did the fix actually help?

Try asking: **“Next time we use the exporter, check whether the fix helped.”**

When you actually use the exporter again, your agent can report what happened as you wrap up that session. If the result is unclear, the check can stay open. It’s not a calendar reminder.

<details>
<summary>What’s needed for these checks?</summary>

Your agent needs the full `brain-save` skill and access to the files in your memory folder. Connecting only the MCP server isn’t enough. Setup and repair don’t create checks. Check records stay outside the search index, but can be included if you sync your folder.

</details>

## Get started

**Ask your agent to install Symbiosis Brain.** Open Claude Code, OpenCode, or Codex on your computer and paste this message:

```text
Please set up Symbiosis Brain
for the app I’m using.
Follow the official guide:
https://github.com/Krill113/symbiosis-brain
Use my existing client and profile.
Tell me if I need to approve anything
or restart the app.
Check that the memory tools work.
If my app supports automatic hints,
check that one reaches my agent
during a normal request.
```

**Prefer to set it up yourself?** Pick your app: [Claude Code](docs/claude-code-setup.md) · [OpenCode (Windows setup)](opencode/README.md#install) · [Codex](docs/codex-quickstart.md).

<details>
<summary>Using another app that supports MCP?</summary>

Symbiosis Brain is a local MCP memory server. Register `symbiosis-brain serve --vault <path>` in your app, using the path to your memory folder. Your agent can search, read, and write those notes. Connecting the server alone doesn’t add automatic hints or the learning workflow.

</details>

<details>
<summary>Running a local model in OpenCode v2?</summary>

On supported connections, Brain can deliver new hints without making the model process the whole conversation again. Follow the [stable prompt prefix setup](opencode/README.md#stable-prompt-prefix-for-local-opencode-v2-models). If the app can’t safely reuse earlier messages, getting the current hint to your agent takes priority.

</details>

## Your memory stays yours

You choose a folder for your notes. Brain calls it a *vault*. The notes are plain Markdown files you can read, edit, back up, or open in Obsidian.

**Search runs on your computer.** Brain can find notes by keyword or meaning without a model API key. The first run may download a small model for search.

**What leaves your computer?** When Brain gives your agent a hint, it becomes part of the conversation sent to the model you use. If you use a cloud model, those hints can go to that provider. If you set up folder sync, your notes can also go to the destination you choose.

### Cross-project recall

By default, automatic hints come from the current project and your global notes. You can also let Brain suggest up to two short hints from other projects. Each includes the source so your agent can check whether it applies.

<details>
<summary>How to enable hints from other projects</summary>

In Claude Code, OpenCode, or Codex, set `SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT` to the absolute path of your **fully authorized vault** in the trusted launcher environment before starting the client, not in project configuration. Do not grant this access if you have authorized only part of the vault. To disable only the external layer, set `SYMBIOSIS_BRAIN_CROSS_PROJECT=0` in the same environment.

</details>

## Updating Brain

From **0.7.8** on, click **Update Brain** in the Windows tray when an update is available, or run `symbiosis-brain update`. Prefer chat? Ask your agent to run that command and report the result. No agent is required.

**On 0.7.7?** The button and command aren't in that release yet. For a standard uv install, run this once:

```sh
uvx --isolated --python 3.13 --no-config --default-index https://pypi.org/simple --from symbiosis-brain==0.7.8 symbiosis-brain update --bootstrap
```

[Other installations and update results](https://github.com/Krill113/symbiosis-brain/blob/v0.7.8/docs/updating-brain.md)

## Further reading

- [Claude Code setup, updates and troubleshooting](docs/claude-code-setup.md)
- [Guarded note operations and reading large notes](docs/guarded-note-operations.md)
- [Changelog](CHANGELOG.md) · [Release notes](docs/release-notes/) · [Issues and feedback](https://github.com/Krill113/symbiosis-brain/issues)

Contributions are welcome. Use synthetic fixtures only; never commit private vault content or personal data. For local checks, run `uv run pytest`.

[![PyPI](https://img.shields.io/pypi/v/symbiosis-brain.svg)](https://pypi.org/project/symbiosis-brain/)
[![Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

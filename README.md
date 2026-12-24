# Symbiosis Brain

**What if your AI assistant got better at working with you every day?**

A new conversation shouldn’t feel like starting over.

Symbiosis Brain gives your AI agent a lasting memory of your work together. Over time, it becomes more like a personal assistant who understands what you’re doing, why you’re doing it, and how you like things done.

## What changes in practice?

- 🧠 **It gets to know you.** Your assistant remembers your preferences, your project goals, and the reasons behind your decisions.
- ⏱️ **Less time explaining, more time doing.** Short hints help your agent pick up where you left off. You can spend less of your usage allowance piecing together old conversations.
- 💡 **It remembers when it matters.** While your agent works, Brain can point it to a past mistake, a solution that worked, or the right tool for the job. You don’t have to ask it to look.
- 🔗 **It connects the dots.** Your assistant can [apply lessons from one project to another](#cross-project-recall) when they share a memory folder.
- 📈 **It learns from experience.** If a mistake keeps coming up, your agent can suggest a rule to prevent it. If a task becomes routine, it can offer to automate it.
- 🔒 **Your memory stays yours.** Your notes live on your computer. You can read them, edit them, and keep using them if you change agents or AI models.

*Your agent learns to work better with you. The AI model itself doesn’t need retraining.*

**Works with Claude Code, OpenCode, and Codex.**

[Get started](#get-started) · [See how it learns](#how-your-agent-learns)

![Claude Code, Codex, and OpenCode as original cartoon characters wearing matching brain hats.](https://raw.githubusercontent.com/Krill113/symbiosis-brain/main/docs/images/brain-hats.svg)

## What that looks like

### A weekly update that gets easier to write

> **This week:** You say, “Put the decisions first in my weekly update.”
>
> **Next week:** Your assistant opens the draft with the decisions, without a reminder.
>
> **A few weeks later:** It notices it keeps pulling completed tasks from the same checklist. It suggests a small script to gather them. Next time, it can use that script and draft the update for you to review.

![A real memory graph alongside an example preference: put decisions first in weekly updates.](https://raw.githubusercontent.com/Krill113/symbiosis-brain/main/docs/images/memory-in-practice.png)

*Left: a real Brain memory in Obsidian. Each dot is a note, and the lines connect related notes. Right: an example of a preference your assistant could remember for next week.*

### More examples from everyday life

<details>
<summary>🏠 Choosing a dishwasher that fits the kitchen you planned months ago</summary>

You planned your kitchen with your assistant and left a 45 cm opening for a dishwasher. Months later, in a new chat, you ask, “Which dishwasher should I buy?”

Brain can bring up that measurement. Your assistant can check whether the plan changed and compare models that fit, even though you never mentioned the renovation.

</details>

<details>
<summary>📊 Counting orders without repeating last month’s mistake</summary>

> **Last month:** Your assistant counted a few orders twice. You spotted the problem: the spreadsheet has one row per item, not one row per order. Your assistant saved the fix.
>
> **Today, in a new chat:** “How many orders did we get this month?”
>
> As your assistant works on the spreadsheet, Brain brings up the earlier correction. Your assistant checks the columns and counts each order number once, even when the order contains several items.

You asked for a number. You didn’t have to remember the spreadsheet quirk or dig up last month’s chat.

</details>

<details>
<summary>💡 Troubleshooting a smart bulb with a clue from your router setup</summary>

A month ago, you and your AI assistant set up a separate Wi-Fi network for smart devices. Today, you’re working together in a new chat to figure out why a new bulb won’t show up in your smart home app.

Brain can bring up that earlier decision. Instead of asking you to explain your whole setup again, your assistant can start with a simple check: “Which Wi-Fi network did you connect the bulb to?”

</details>

<details>
<summary>💻 Reusing a fix from another software project</summary>

An update broke one app’s reports because a shared library changed how it reads dates. Your agent saved the fix and the versions it applied to.

When another app starts dropping rows from its reports, Brain can surface that note. Your agent can check the library version and test the date format before trying the same fix.

</details>

*These examples use [cross-project recall](#cross-project-recall), on by default for projects that share a memory folder.*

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

**Prefer to set it up yourself?** Pick your app: [Claude Code](https://github.com/Krill113/symbiosis-brain/blob/main/docs/claude-code-setup.md) · [OpenCode (Windows setup)](https://github.com/Krill113/symbiosis-brain/blob/main/opencode/README.md#install) · [OpenCode (macOS manual setup)](https://github.com/Krill113/symbiosis-brain/blob/main/opencode/README.md#macos-manual-setup) · [Codex](https://github.com/Krill113/symbiosis-brain/blob/main/docs/codex-quickstart.md).

<details>
<summary>Using another app that supports MCP?</summary>

Symbiosis Brain is a local MCP memory server. Register `symbiosis-brain serve --vault <path>` in your app, using the path to your memory folder. Your agent can search, read, and write those notes. Connecting the server alone doesn’t add automatic hints or the learning workflow.

</details>

<details>
<summary>Running a local model in OpenCode v2?</summary>

In [OpenCode 2](https://github.com/Krill113/symbiosis-brain/blob/main/opencode/README.md#when-hints-appear), Brain normally places new hints after your message or the tool results. This lets the model reuse cached conversation history without a model-specific setting. If the app can’t safely reuse earlier messages, getting the current hint to your agent takes priority.

</details>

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

## Your memory stays yours

You choose a folder for your notes. Brain calls it a *vault*. The notes are plain Markdown files you can read, edit, back up, or open in Obsidian.

**Search runs on your computer.** Brain can find notes by keyword or meaning without a model API key. The first run may download a small model for search.

**What leaves your computer?** When Brain gives your agent a hint, it becomes part of the conversation sent to the model you use. If you use a cloud model, those hints can go to that provider. If you set up folder sync, your notes can also go to the destination you choose.

### Cross-project recall

> **Your projects may be separate. Your experience shouldn't be.**

- **Connected projects.** When you change a shared library, a note from another project can remind your agent which apps depend on it.
- **Reusable solutions.** A script or workaround from one project can give your agent a starting point in another.
- **Shared lessons.** A past mistake can prompt your agent to check an assumption before repeating it elsewhere.

When you ask a question in a recognized project, Brain first looks for local and global notes. By default, it can also suggest up to two relevant notes from other projects in the same memory folder. Each suggestion includes a path and short summary that your agent can check. This applies to new installations and updates with automatic recall, not to an MCP connection alone.

<details>
<summary>How do I keep personal notes out of work suggestions?</summary>

Set any of these in the environment that starts Claude Code, OpenCode or Codex, then restart the app (including the OpenCode server). Don’t put them in a project file.

- **Turn off cross-project hints:** `SYMBIOSIS_BRAIN_CROSS_PROJECT=0`. Local and global hints still work.
- **Exclude whole projects:** `SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_SCOPES=personal,diary` uses the exact scope names on the source notes.
- **Exclude folders:** `SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_FOLDERS=studio/private,lab/drafts` uses paths relative to your memory folder, including subfolders. Use commas between entries.

These filters apply only to automatic suggestions from other projects. They do not restrict direct searches, reads, or what’s quoted in other notes. Use separate memory folders if you need access isolation. If you previously set `SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT`, hints remain limited to that vault.

</details>

## Updating Brain

From **0.7.8** on, click **Update Brain** in the Windows tray when an update is available, or run `symbiosis-brain update`. Prefer chat? Ask your agent to run that command and report the result. No agent is required.

**On 0.7.7?** The button and command aren't in that release yet. For a standard uv install, run this once:

```sh
uvx --isolated --python 3.13 --no-config --default-index https://pypi.org/simple --from symbiosis-brain==0.7.8 symbiosis-brain update --bootstrap
```

**Upgrading to 0.8.1?** Brain switches legacy BGE indexes to multilingual E5, even if an earlier setup specified BGE. Update every installation sharing the memory folder before restarting one client for the first rebuild. [Update guide and manual connections](https://github.com/Krill113/symbiosis-brain/blob/v0.8.1/docs/updating-brain.md)

## Further reading

- [Claude Code setup, updates and troubleshooting](https://github.com/Krill113/symbiosis-brain/blob/main/docs/claude-code-setup.md)
- [Guarded note operations and reading large notes](https://github.com/Krill113/symbiosis-brain/blob/main/docs/guarded-note-operations.md)
- [Changelog](https://github.com/Krill113/symbiosis-brain/blob/main/CHANGELOG.md) · [Release notes](https://github.com/Krill113/symbiosis-brain/tree/main/docs/release-notes/) · [Issues and feedback](https://github.com/Krill113/symbiosis-brain/issues)

Contributions are welcome. Use synthetic fixtures only; never commit private vault content or personal data. For local checks, run `uv run pytest`.

[![PyPI](https://img.shields.io/pypi/v/symbiosis-brain.svg)](https://pypi.org/project/symbiosis-brain/)
[![Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/Krill113/symbiosis-brain/blob/main/LICENSE)

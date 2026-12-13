# Symbiosis Brain

**Turn the AI agent you already use into a personal assistant that gets to know how you work.**

It remembers what you decided and why, suggests the right tools when you need them, and finds ways to make repeated tasks easier. You spend less time explaining things again.

Works with **Claude Code, OpenCode, and Codex**. Your notes are stored in a folder you choose.

[Set it up with your agent](#get-started) · [See how it learns](#how-your-agent-learns)

[![PyPI](https://img.shields.io/pypi/v/symbiosis-brain.svg)](https://pypi.org/project/symbiosis-brain/)
[![Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

![Claude Code, Codex, and OpenCode as original cartoon characters wearing matching brain hats.](docs/images/brain-hats.svg)

*Pick the app you use. Your notes can go with you if you switch.*

## What working together feels like

*An example: your weekly update.*

> **This week:** You say, “Put the decisions first in my weekly update.”
>
> **Next week:** Your assistant puts them first without being reminded.
>
> **A few weeks later:** It notices it keeps collecting the same information. It makes a small helper that gathers completed items from your checklist. Next time it uses the helper and drafts the update for you to review.

![A real memory graph alongside an example preference: put decisions first in weekly updates.](docs/images/memory-in-practice.png)

*On the left, a real Brain memory shown in Obsidian: dots are notes and lines connect related notes. On the right, an example of a preference your assistant could remember for next week.*

- **Pick up where you left off.** Your assistant can bring back what you decided, why you decided it, and what you planned to do next.
- **Get a useful hint while it still matters.** A lesson from last time or a suggestion about which tool to use can come up during the task. You can also choose to [bring in lessons from other projects](#cross-project-recall).
- **Repeat yourself less.** Short hints let your assistant look up details only when needed. There's less to explain again and less old conversation taking up space.

## How your agent learns

Your assistant gets better at working with you by remembering what helped and making useful routines easier to repeat. It doesn't retrain the AI model.

### Learn from mistakes and corrections

When something goes wrong, your assistant can save what happened, what worked instead, and why. A correction doesn't have to get buried in an old chat. When a similar task comes up, the lesson can come back while there's still time to use it. If the same command keeps causing trouble, the assistant can set up a warning before it runs again.

### Turn repeated work into helpers

Learning isn't only about mistakes. Your assistant can notice work it gets **right** but keeps doing from scratch: gathering updates, checking the same files, or preparing the same kind of report. It looks for a helper it can reuse first. If the steps are predictable, it can write a small **script**. If the steps need judgment, it can draft a **skill**: reusable instructions for how to do that kind of work.

What matters is being able to find the helper again. When a similar task comes up, Brain can point your assistant to the helper so it can spend more time on the part that needs thought. Your assistant tells you about small, reversible helpers it makes. New skills are installed only after you approve them; bigger changes start as a proposal.

## Get started

**Ask your agent to install Symbiosis Brain.** Open Claude Code, OpenCode, or Codex on your computer and paste this message:

```text
Please set up Symbiosis Brain
for the app I'm using.
Follow the official guide:
https://github.com/Krill113/symbiosis-brain
Use my existing client and profile.
Tell me if I need to approve anything or restart.
Check that the memory tools work and, if my client
supports automatic hints, that a hint reaches a normal request.
```

**Prefer to set it up yourself?** Pick your app: [Claude Code](docs/claude-code-setup.md) · [OpenCode (Windows setup)](opencode/README.md#install) · [Codex](docs/codex-quickstart.md).

<details>
<summary>Using another MCP client?</summary>

Register `symbiosis-brain serve --vault <path>` to use the memory tools. MCP registration alone doesn't add automatic recall or the learning workflow.

</details>

Each adapter uses its host's context channel. When the host can deliver a new hint in time without changing earlier messages, Brain prefers that path; current guidance takes priority over prompt caching. For a local OpenCode v2 model, see [stable prompt prefix setup](opencode/README.md#stable-prompt-prefix-for-local-opencode-v2-models).

## Updating Brain

Your agent can tell you when an update is available. On Windows, you can also check from the tray. To move from 0.7.6 to 0.7.7, start with the [official guide for v0.7.7](https://github.com/Krill113/symbiosis-brain/blob/v0.7.7/docs/updating-brain.md) before replacing the package.

### Field checks

Ask your agent: **“Next
time we use the exporter, check whether the fix helped.”** Once you agree on a
check, the agent reports what happened at the relevant session wrap-up. This is
not a calendar reminder. Setup and repair do not create checks. Use a client
with the full `brain-save` skill and filesystem access to its configured vault;
connecting only the MCP server is not enough. Cards are outside the Brain index
but may still be included in vault sync.

## Your memory stays yours

The vault is a folder of plain Markdown you can read, edit, back up, or open in Obsidian. Search runs locally with keyword and semantic matching; Brain doesn't need a model API key for search. The first run may download an embedding model. When Brain gives your agent a hint, that hint becomes part of the agent's context and follows your client's model settings. If you configure vault synchronization, notes can also go to the destination you choose.

### Cross-project recall

By default, automatic recall draws on the current project and global notes. The optional second layer can also surface up to two short hints from other projects, with source paths so the agent can check whether the advice applies.

To enable it in Claude Code, OpenCode or Codex, set `SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT` to the absolute path of your **fully authorized vault** in the trusted launcher environment before starting the client, not in project configuration. Do not grant this access if you have authorized only part of the vault. To disable only the external layer, set `SYMBIOSIS_BRAIN_CROSS_PROJECT=0` in the same environment.

## Further reading

- [Claude Code setup, updates and troubleshooting](docs/claude-code-setup.md)
- [Guarded note operations and reading large notes](docs/guarded-note-operations.md)
- [Changelog](CHANGELOG.md) · [Release notes](docs/release-notes/) · [Issues and feedback](https://github.com/Krill113/symbiosis-brain/issues)

Contributions are welcome. Use synthetic fixtures only; never commit private vault content or personal data. For local checks, run `uv run pytest`.

[Apache 2.0 license](LICENSE).

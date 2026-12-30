# Installed-host acceptance

## macOS prompt hints

Field report, 2026-12-24: Brain 0.8.1, OpenCode Desktop 2.6.7, macOS 27.3.1
on Apple Silicon. After adding the optional `plugins` entry to the manual
profile and fully restarting OpenCode, the first ordinary prompt reached the
model with a `Relevant experience` block containing five note summaries.
No manual search was requested. The evidence was the model request, not MCP
connectivity. This was not a paired plugin-on/off test in fresh chats. Neither
action hints nor the relevance of the five summaries were evaluated.

During the upgrade, three servers opened the same vault on reload. The index
still reported BGE and a pending transition despite `Ready: yes` and matching
counts. After all servers for the vault stopped, a single standalone server
published E5. After client restart, the active model, index sync and three
Russian searches were checked.
See [Search and restart](../../docs/updating-brain.md#search-and-restart).

## 0.7.10 candidate: OpenCode 2.6.4 on Windows

`opencode run --standalone --format json -m fixture/probe` exited 0 with a
disposable profile and a loopback Chat Completions endpoint. A test plugin used
the built coordinator and v2 hook bridge with a synthetic worker, advancing the
coordinator clock by 1,800,001 ms per request. The title request had no hint.
With 0.7.9 the second work request moved guidance to system and changed the
prefix. With the candidate, all 19 transitions across 20 work requests preserved
the complete previous message array as a prefix, including the system message.
The first trial included tool errors. A subsequent candidate run with 19
successful `read` results and 20 distinct hints of over 3,100 characters each
preserved all 19 prefixes. Each work request contained exactly one memory
cue at the original user message, none in the title request. This checks wire
messages, not real elapsed idle time, model cache hits or full plugin installation.

## 0.7.6: OpenCode 1.19.6 and 2.5.1 on Windows

Both hosts loaded server and TUI plugins from the same directory tuple. A synthetic project, a disposable profile and a loopback model endpoint were used. With the Brain adapter enabled, a token present only in the synthetic vault appeared in the normal model request. The no-plugin control did not contain the token. These checks cover request delivery, not how any particular model uses the hint.

The v2 shell hook does not identify a local vs. remote execution target, so Brain does not inject local vault or Python paths into that hook. MCP and automatic context do not depend on this injection. On v2 the host can discover the TUI from the server directory even if an existing CLI configuration does not import old TUI options.

## 0.7.7 candidate: OpenCode 2.5.1 chronological context

The existing system-context path remains the default. For a verified local OpenAI-compatible Chat Completions route, set `SYMBIOSIS_BRAIN_OPENCODE_STABLE_PREFIX_MODEL` in the OpenCode v2 server process environment to the exact `providerID/modelID`. Leave the installer-owned plugin tuple unchanged. The OpenCode v2.5.1 `session.context` hook receives a `Model.Ref`, not an effective protocol/endpoint; `session.model.request` can override `baseURL` only after message shaping. An unset or different identifier, including OpenCode v1, keeps the existing delivery. See the [launcher example](../README.md#stable-prompt-prefix-for-local-opencode-v2-models).

With separate disposable profiles and a synthetic vault, the native v2 binary sent three turns through a loopback provider. One turn made parallel successful and failing `read` calls plus a `shell` call matched by a real Brain action rule. In the first request after those results the action hint moved from the system block to a separate advisory user-role message. The prior wire messages were unchanged; the following request replayed the hint at its original position, then withdrew it at the new input boundary. All original tool results were preserved. A second session did not receive the first session's action hint. The real coordinator also delivered matched prompt routes on the first request of the admitted turn. Changing only the matched prompt phrase and the matched shell command to near misses omitted both corresponding hints, while an unchanged second route still matched. V1 keeps the system carrier; the shared coordinator can now produce prompt-route hints there too. This proves wire delivery on the tested v2 encoder, not llama.cpp token reuse or model behavior. Capability updates, expiry, unknown route, changed history, compaction and scope change are covered in the adapter hook tests. Model/template acceptance and native lifecycle checks are separate gates.

## Historical 0.7.1 check: OpenCode 1.19.0

Checked on Windows with a synthetic vault/project and a disposable profile,
using the built 0.7.1 wheel's package resources, not a developer package fallback.
No provider credentials or production configuration were copied.

## Fresh checks

- Public `init-vault` and `setup opencode` completed; package origin was verified
  under extracted wheel `site-packages` resources. A separate fresh-venv wheel
  upgrade/setup/doctor/uninstall test also passed.
- Native `debug paths` reported owned home/data/config/cache/state/temp paths.
- Native `debug config` accepted one flat server tuple bound to the synthetic
  vault. Native `debug skill` resolved `brain-init` and `brain-save` to the
  packaged canonical skill directory. No `--pure` mode was used.
- An owned local `serve` process exposed the normal 14-tool catalog; the Brain
  MCP server was connected. The owned process tree was terminated and waited.
- The actual Orca-hosted TUI loaded the packaged TUI module and rendered
  `Model: ? · Context: ? · MCP: 1/1` before any model turn. Slash autocomplete
  displayed `/brain-init`, `/brain-save` and `/brain-sync` with their descriptions.
  Only the disposable test terminal was closed after inspection.
- Live hook/skill/config canaries recorded no changes during these probes.
- A native `run` turn used a synthetic local OpenAI-compatible endpoint to
  inspect the actual request boundary. A fresh random reference existed only in
  the synthetic vault's critical facts, not in the user prompt: the endpoint
  observed it with the packaged adapter enabled and did not observe a new
  reference with the plugin omitted. Both runs completed. The endpoint returned
  a fixed response; this establishes request-context delivery, not a remote
  model's semantic use of the note.

## Host dependency bootstrap

In a sterile offline profile, both the Brain plugin and an independent minimal
plugin stalled during host configuration loading. A no-plugin control returned.
After preparing the host's pinned `@opencode-ai/plugin@1.19.0` dependency inside
the disposable profile, both minimal-control and packaged-Brain probes returned.
This does not establish that a fresh OpenCode profile is usable offline merely
because the Brain wheel contains its own assets.

## Evidence boundaries

The registration/TUI probes made no model request; the request-boundary probe
used only a local synthetic endpoint, without provider credentials or a remote
model. Earlier bounded 1.19 implementation checks cover hidden-token use,
native/MCP result preservation, child/helper
behavior, responsive footer and Orca/commands coexistence; they remain historical
evidence, not a claim that every scenario was repeated on the release wheel.

Real-profile deployment, provider-specific work, narrow-screen/model-switch
replay and multi-project field usefulness remain separate acceptance activities.
No public publication or automatic live-profile installation follows from these
checks. The synthetic probe is not a claim of operating-system sandboxing.

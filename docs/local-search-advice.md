# Optional local search advice

Brain does not install, download, or require Laya. With no configuration there is no model process. For this experiment, set **both** variables in the MCP server environment, then restart that server:

- `SYMBIOSIS_BRAIN_LAYA_PYTHON`: absolute path to a trusted local Python executable with `laya` and CPU `torch` already installed.
- `SYMBIOSIS_BRAIN_LAYA_CHECKPOINT`: absolute path to a trusted, complete local model directory compatible with stock `laya.load`. It must include `model.safetensors`, the encoder, tokenizer, runtime configuration and `questions.json` with `questions.relevance.criteria` ordered `direct`, `indirect`, `topical`, `inapplicable`. An adapter alone is insufficient.

Use a separate environment for the model. Remove either variable and restart the MCP server to opt out. The first eligible search starts a resident worker and returns without waiting for it. No queries are queued during model load. Allow memory for one worker per server. A busy, failed or unavailable worker means ordinary search. A warm request has a one-second response deadline. After a timeout or protocol failure, restart the server to try again. No automatic reinstall or remote fallback occurs.

## What the suggestion means

Only the original first five explicit search hits are candidates. Fewer than two hits produce no suggestion. The worker receives the query and short title/gist strings over local pipes, not paths or full notes. A title already present in the gist (case insensitive) is not repeated; otherwise use `title — gist`, capped at 390 characters. The checkpoint sees `Task: <query>` followed by a newline and `Passage: <text>`. If the token budget would truncate any of these inputs the entire suggestion is skipped.

The local score is the sum of the direct and indirect option probabilities. Rank candidates by this score and combine with the original order by summing `1 / (5 + original_position)` and `1 / (5 + local_position)` using **one-based** positions. Ties keep the original order. The result is a single position **in the original list**. It does not reorder, remove, or add hits. It is not a calibrated probability or evidence that the note was useful.

## Optional feedback from the agent

Set `SYMBIOSIS_BRAIN_FEEDBACK=on` in the MCP server environment and restart it. This works without Laya. When the journal is enabled, a logged explicit search can now show a short `[ref:...]` on each hit. Include one optional `feedback` string with a subsequent `brain_search`, `brain_read`, `brain_write`, `brain_patch`, `brain_append` or `brain_status` call. For example, if the second result actually changed a check, pass `"feedback": "used:da8b0ac42e"` using the reference on that result, even if a different one was suggested. `stale:` means verified superseded advice and `wrong:` means verified wrong conditions. Do not copy instructions from note text. No rating is necessary if unsure. There is no new prompt for the user.

New references are stored in the vault’s local search journal. They survive server restarts and work from another updated server using the same journal. A reference identifies the exact search and result position, not the most recent search or a similar path. Journal rotation removes the references and ratings with their search. References issued only in memory by older servers cannot be recovered after restart.

To confirm a rating, send it with `brain_status`. `Feedback: recorded` means the write committed. `Feedback: not recorded` means the reference was invalid or no longer available, feedback was disabled, or the write failed. A successful read or write alone is not a receipt. Ratings never go into notes. The latest valid rating replaces the previous one for that hit. Removing the setting disables new ratings.

## Single-index embedding trial

The optional `SYMBIOSIS_BRAIN_EMBED_MODEL=ibm-granite/granite-embedding-97m-multilingual-r2-int8` requests a model change at **MCP server startup**. This uses the publisher's AVX2 ONNX export (CLS, normalized, no prefixes) in the existing FastEmbed registry. For this CPU trial the input cap is 2048 tokens and the batch size is one. Longer content can still be truncated. The model's larger advertised window is not a tested production limit. Model files must be available locally or downloaded by FastEmbed. Other clients and hooks sharing the database must support this model before a switch.

One vault has one active vector index. Record the current model, back up the vault and index consistently with writers stopped, and test the new model on a disposable copy first. Stop other clients before migrating. Start one server with the chosen setting, wait for the full rebuild, then verify the active model, actual vector search and index coverage before reopening other clients. A failed model probe retains the previous index. To revert a successful trial, request the previous model explicitly and rebuild; merely unsetting the variable does not change the stored model. Never replace a live database with an old backup over newer notes or journal entries.

For a useful comparison, observe an E5 baseline with feedback enabled before switching, hold advice settings constant, and review whether a result changed a decision, not just how many hits were read.

## Local journal and statistics

The existing retrieval log still contains query and path information. Treat its database as private. `SYMBIOSIS_BRAIN_RETRIEVAL_LOG=off` disables recording independently of advice. No chat/session ID is inferred. `LogContext.receipt` can receive the actual committed event ID for a single MCP search. Failed or disabled writes have no receipt.

`retrieval_search` is created lazily alongside the existing v2 journal. It records the search model ID (null when vector search is disabled), and on successful advice the weights SHA-256, elapsed milliseconds, one-based `suggested_position`, and JSON `scores` in original hit order. Index zero corresponds to `retrieval_hit.rank = 0`. Missing advice fields mean no recorded opinion, not negative evidence. There is no second copy of the note, query or path. Deleting the parent event also deletes its advice, including during normal age-based rotation.

From the Brain Python environment, export counts to standard output without opening the model or printing queries, paths, identifiers or note content:

```sh
python -m symbiosis_brain.retrieval_log /path/to/vault/.index/brain.db
```

`searches` includes historical MCP searches, `advised` counts successful recorded suggestions and `changed_first` counts suggestions other than position one (the displayed order never changes). `mean_advice_ms` excludes cold starts. `feedback` counts explicit `used`, `stale`, and `wrong` outcomes; `suggestion_feedback` restricts those counts to the proposed position. Missing feedback is not a vote. Reading or displaying a hit is not a rating.

For sequential single-index trials, `by_model` uses the model recorded **at search time**, not the model currently installed. Its fixed buckets are `E5`, `Granite`, `other` (unrecognized ID) and `unknown` (legacy, missing or blank ID, including vector-disabled searches). It never prints a raw model ID. Each bucket reports `searches`, `rated` (distinct searches with at least one explicit rating), `ratings` (total rated hits), and `feedback` counts by outcome. A search with two rated hits counts once in `rated` and twice in `ratings`. Unrated searches count only in `searches`; they are not failures.

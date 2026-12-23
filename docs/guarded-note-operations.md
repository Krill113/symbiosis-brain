# Guarded note operations

`brain_write` creates by default. If a note exists, inspect the conflict and use `brain_append` or `brain_patch` for local changes. For an intentional full rewrite, confirm that the active endpoint advertises `mode=replace` and `expected_revision`; repeat the check after a reconnect. If you cannot verify the schema, do not send replacement parameters: older endpoints may ignore them. Read all `view=raw` pages at one revision and submit the complete body with that `expected_revision`. The digest compares bytes, not note generation. Reserved or unmanaged paths, including symlink aliases, are no longer writable through the guarded tools.

## When a call does not complete

- A conflict or `WRITE_NOT_COMMITTED` did not publish a new note through that call.
- `WRITE_COMMITTED_REPAIR_NEEDED` means the disk has already been written; the reported revision and stages describe that commit, not an unchanged rejection. `lock-release` means the note lock could not be removed; it can appear alongside an earlier failed stage. Do not retry the mutation or automatically revert it.
- A crash, lost response, or uncertain publish boundary is unknown. Pause writes to the note and inspect the actual bytes, the operation log, relations and vector state before deciding what to do. Record a missing log entry as a discrepancy; do not backfill it by replaying the operation.
- Incremental sync is not a guaranteed repair for committed notes with stale relations or a present stale vector. Use a separately authorized, verified offline repair if available; otherwise mark the index unverified and escalate.

## Legacy UTF-8 BOM indexes (offline only)

A note previously indexed with its YAML in the body can have both a matching file hash and a stale vector. After backing up the vault and index, stop all clients and writers as described below. From the matching source checkout and virtual environment, first test on an isolated copy: `python -m scripts.repair_bom_index --vault <vault> wiki/example.md`. Supply only reviewed, unchanged, single-header paths with a leading BOM. This updates the existing index (including vectors), not the Markdown. It does not merge multiple headers. A second BOM before another header needs separate review, including conflicting signatures.

This is not a batch transaction. On failure keep clients stopped: inspect and rerun the same reviewed paths, or restore the offline backup. Verify note bytes, metadata, links and search in the intended scope before reopening; matching row counts alone are insufficient.

## Deployment and rollback boundary

Before activation, inventory the vault's MCP runtimes, CLI jobs, hooks and restart paths. Drain and exclude legacy writers, verify one guarded cohort shares a lock directory on a supported local filesystem, and do not activate if this cannot be confirmed. Run startup/manual sync, rename, rotation, delete and out-of-band changes only in separate quiesced maintenance windows; the write guard does not serialize them or replace an operator check. Do not reconnect a legacy server that restores implicit overwrite: keep writes offline if the guarded server cannot be retained. An aged lock is not proof its holder is gone; remove a leftover lock only in quiesced maintenance after confirming there is no holder.

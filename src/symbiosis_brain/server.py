import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from symbiosis_brain import provenance
from symbiosis_brain import feedback, retrieval_log
from symbiosis_brain.graph import GraphTraverser
from symbiosis_brain.search import (
    FTS_MODE_ANY,
    SearchEngine,
    _model_loadable,
    _reindex_lock,
    dedup_candidates,
)
from symbiosis_brain.storage import Storage, vector_drift
from symbiosis_brain.sync import SyncResult, VaultSync
from symbiosis_brain.temporal import TemporalManager
from symbiosis_brain.markdown_parser import parse_note, render_note, merge_frontmatter, load_frontmatter
from symbiosis_brain.sections import frontmatter_span, reject_nested_bom_header
from symbiosis_brain.lint import VaultLinter
from symbiosis_brain.atomic_write import atomic_write_text
from symbiosis_brain.write_lock import NoteLockReleaseError, note_write_lock
from symbiosis_brain.note_io import managed_note_path, note_revision
from symbiosis_brain.note_read import READ_TOO_LARGE, ReadError, fits_result, fits_text, read_page
from symbiosis_brain.gist_limits import GIST_SOFT_LIMIT
from symbiosis_brain.validation import validate_note, ValidationError, new_links_introduced
from symbiosis_brain.parent_watchdog import start_parent_watchdog
from symbiosis_brain.sqlite_health import sqlite_warning
from symbiosis_brain.update import release_status

import frontmatter
import yaml

logger = logging.getLogger("symbiosis-brain")


class _SharedRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that survives rollover failing because another
    serve process still has serve.log open. On Windows, renaming an
    open file raises OSError, and the stdlib handler would let that
    escape from a logging call and drop records; instead keep appending
    to the current file until this process' own rollover succeeds."""

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:
                self.stream = self._open()


def _setup_logging(vault_path: Path) -> None:
    """File log for serve — stderr is discarded by MCP hosts after handshake,
    so without this every logger.info/warning from _init is lost. Idempotent:
    repeated calls (tests) replace the handler instead of stacking it."""
    for h in list(logger.handlers):
        if isinstance(h, logging.handlers.RotatingFileHandler):
            logger.removeHandler(h)
            h.close()
    level = os.environ.get("SYMBIOSIS_BRAIN_LOG_LEVEL", "INFO").upper()
    if level not in logging.getLevelNamesMapping():
        level = "INFO"
    log_dir = vault_path / ".index"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = _SharedRotatingFileHandler(
        log_dir / "serve.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s pid=%(process)d %(message)s"))
    logger.setLevel(level)
    logger.addHandler(handler)


app = Server("symbiosis-brain")

_storage: Storage | None = None
_search: SearchEngine | None = None
_sync: VaultSync | None = None
_graph: GraphTraverser | None = None
_temporal: TemporalManager | None = None
_vault_path: Path | None = None
_linter: VaultLinter | None = None
_ready: asyncio.Event | None = None


def _apply_targeted_index(sync_result: SyncResult) -> None:
    """Apply one sync diff to the vector index: drop vectors of removed notes,
    (re)embed added and updated ones.

    Single implementation shared by _init and the brain_sync tool — the loop used
    to be copy-pasted in both (B6b) with nothing keeping the copies in step.

    Holds _reindex_lock even though this is not a reindex — the steady-state
    caller (stored_model == target_model, the common case on every startup)
    never enters _init's own lock blocks at all, so without a lock HERE its
    index_note/delete_vec calls can land between another process's
    _recreate_vec_table() DROP and CREATE, or into a table already recreated
    for a different dimension than the vectors these calls are about to
    write. Cheap when uncontended (the lock is only ever actually held
    elsewhere during a model-change migration, which is rare)."""
    with _reindex_lock(_storage.db_path):
        for path in sync_result.removed:
            _search.delete_vec(path)
        # A move is reported ONLY in `moved` — not as removed + added — so it
        # would touch nothing here and leave the vector under the old path,
        # silently, until the next repair_index. Same bytes, same vector: re-key
        # the row instead of embedding again.
        for old_path, new_path in sync_result.moved:
            _search.move_vec(old_path, new_path)
        for path in sync_result.added + sync_result.updated:
            note = _storage.get_note(path)
            if note is None:
                continue
            _search.index_note(path, f"{note['title']}\n{note['content']}")


def _rotate_retrieval_log(db_path: Path) -> None:
    """Daily gate + the `retrieval_log_rotated_at` stamp (I-11).

    Both live HERE, not in retrieval_log.rotate: the rotator has one job (two
    DELETEs on its own connection) and knows nothing about Storage. Once per
    process start, at most once per day.
    """
    today = datetime.now(timezone.utc).date().isoformat()
    last = _storage.get_schema_version(retrieval_log.ROTATED_AT_KEY)
    if last is not None and str(last) == today:
        return
    deleted = retrieval_log.rotate(db_path, days=retrieval_log.RETENTION_DAYS)
    _storage.set_schema_version(retrieval_log.ROTATED_AT_KEY, today)
    if deleted:
        logger.info("Retrieval log rotated: %d events older than %d days deleted",
                    deleted, retrieval_log.RETENTION_DAYS)


def _log_ctx(source: str) -> "retrieval_log.LogContext | None":
    """LogContext for a serve-side retrieval, or None when the log is off (I-5).

    session_id stays NULL and origin stays 'unknown' on purpose: an stdio MCP
    session carries neither ([отчёт 02, P5], §2.5), and a subagent hands the
    hook its PARENT's session id anyway ([отчёт 01, F13]). Inventing 'main'
    here would put a guess into the data the report is built from.
    `client` is the self-reported clientInfo (§3.3), never a literal.
    """
    if _storage is None or not retrieval_log.is_enabled():
        return None
    return retrieval_log.LogContext(
        source=source,
        db_path=_storage.db_path,
        client=provenance.client_id(app),
    )


def _init(vault_path: Path):
    global _storage, _search, _sync, _graph, _temporal, _vault_path, _linter
    _vault_path = vault_path

    # One line per process, before anything touches the database: the next
    # incident must not start with guessing which SQLite build was underneath.
    logger.info("SQLite %s", sqlite3.sqlite_version)
    _sqlite_note = sqlite_warning(sqlite3.sqlite_version)
    if _sqlite_note:
        logger.warning("%s", _sqlite_note)

    db_path = vault_path / ".index" / "brain.db"
    _storage = Storage(db_path)
    _search = SearchEngine(_storage)
    _sync = VaultSync(vault_path, _storage)
    _graph = GraphTraverser(_storage)
    _temporal = TemporalManager(_storage)
    _linter = VaultLinter(_storage, vault_path=vault_path)

    sync_result = _sync.sync_all()
    logger.info("Vault synced: added=%d updated=%d removed=%d moved=%d skipped=%d failed=%d",
                len(sync_result.added), len(sync_result.updated),
                len(sync_result.removed), len(sync_result.moved),
                sync_result.skipped, len(sync_result.failed))
    for rel_path, reason in sync_result.failed:
        logger.warning("Vault sync skipped %s: %s", rel_path, reason)

    # Retrieval-log rotation (I-11). Placement is deliberate: right after
    # sync_all and BEFORE the embedding-model block below, which returns early
    # on two of its three branches. try/except is on the CALL SITE because an
    # exception out of _init is caught by _background_init, logged into
    # serve.log that nobody reads, and the rest of _init — the whole vec-index
    # maintenance — is skipped (§2.6).
    try:
        _rotate_retrieval_log(db_path)
    except Exception:
        logger.debug("retrieval log rotation skipped", exc_info=True)

    # SYMBIOSIS_BRAIN_EMBED_MODEL is a REQUEST to switch embedding models,
    # applied ONLY here, at server startup (З3). SearchEngine itself never
    # reads this var — see _resolve_model_name's docstring in search.py for
    # why: hook and CLI subprocesses get their environment from
    # CLAUDE_ENV_FILE, not from the env the MCP registration launched this
    # server with, and could apply a request the server has not (yet, or
    # ever) migrated the index to — embedding a query with a model the
    # stored vectors don't match. Only the server, serialized under
    # _reindex_lock below, is allowed to move the index and the DB's
    # embedding_model pointer together; every other reader (including this
    # process's own _search, once registered) then finds the new name
    # already sitting in schema_version.embedding_model, in agreement.
    requested_model = os.environ.get("SYMBIOSIS_BRAIN_EMBED_MODEL") or None

    current_model = _search._model_name  # resolved from the DB by
                                          # SearchEngine.__init__, or the
                                          # hardcoded default when the DB has
                                          # no embedding_model row yet
    stored_model = _storage.get_schema_version("embedding_model")
    target_model = requested_model or current_model

    if stored_model is None and target_model == current_model:
        # Bootstrap, no model change requested: byte-for-byte the original
        # behaviour — register the resolved (default) model, and reindex only
        # if the index is already dirty relative to it. Full-rebuild
        # territory only if it turns out dirty: serialize across processes
        # AND re-read the decision input inside the lock — whoever held it
        # before us has very likely just done this exact bootstrap.
        with _reindex_lock(_storage.db_path):
            stored_model = _storage.get_schema_version("embedding_model")
            if stored_model is None:
                # On legacy DBs upgraded into this code path, notes_vec was already
                # populated by the old `index_all()`-on-every-startup behaviour. If the
                # index is consistent with notes (no count drift), it's valid under the
                # current model — just register the model name, don't re-embed.
                # This avoids the 60s parallel-init collision otherwise triggered the
                # first time a freshly-upgraded vault meets multiple cold-starting
                # processes (write-lock contention exceeds busy_timeout).
                if _search.is_index_dirty():
                    logger.info("Bootstrap: notes_vec drift detected, building full index")
                    _search.index_all()
                _storage.set_schema_version("embedding_model", current_model)
                logger.info("Embedding model registered: %s", current_model)
                return
            # Another process completed the bootstrap while we waited — it
            # may have registered a different model than ours, if it also
            # raced a since-changed env request. Re-resolve rather than keep
            # using the _search we constructed before the lock.
            _search = SearchEngine(_storage)
    elif stored_model != target_model:
        # A real model change: the DB was already registered under a
        # different model than SYMBIOSIS_BRAIN_EMBED_MODEL now requests (or
        # this is a fresh/legacy DB and the request names something other
        # than the default). Either way notes_vec must be rebuilt at the new
        # model's dimension before anything embeds with it.
        logger.warning("Embedding model changing (%s -> %s); rebuilding vector index",
                       stored_model or "unset", target_model)
        with _reindex_lock(_storage.db_path):
            stored_model = _storage.get_schema_version("embedding_model")
            if stored_model == target_model:
                # Someone else already applied this exact change while we waited.
                _search = SearchEngine(_storage)
            elif _model_loadable(target_model):
                # Proven loadable BEFORE anything durable changes: only past
                # this point may the old, working notes_vec be dropped. A
                # smoke-test failure (bad name, first-download network
                # failure, full disk) falls through instead, leaving the
                # existing _search (still pointed at the OLD, working
                # stored_model) to serve this and every future process,
                # unchanged, until the request is retried on the next start.
                new_search = SearchEngine(_storage, model_name=target_model)
                new_search._recreate_vec_table()
                # Written BEFORE index_all(): if this process dies mid-rebuild
                # (os._exit(0) from the parent watchdog, disk full, ...),
                # schema_version and notes_vec's dimension are already in
                # agreement, and the existing drift machinery
                # (has_index_delta/repair_index) finishes the job on the next
                # start — instead of a stale name left pointing at a table
                # already sized for the model that never finished indexing.
                _storage.set_schema_version("embedding_model", target_model)
                _search = new_search
                try:
                    _search.index_all()
                    logger.info("Embeddings indexed (full re-build, model change)")
                except Exception:
                    # notes_vec is already correctly sized and registered for
                    # target_model (both writes above already happened) —
                    # just incomplete. Degrade THIS process to FTS-only
                    # rather than let every future search_vector/index_note
                    # raise unguarded; the next process to start will see the
                    # same stored_model == target_model and repair the
                    # remaining rows through the normal targeted/drift path.
                    logger.error(
                        "Full re-embed under %s failed after the index was "
                        "already migrated; disabling vector search for this "
                        "process (FTS only) until the next restart",
                        target_model, exc_info=True)
                    _search._vec_enabled = False
                return
            # else: target_model failed its smoke test above — fall through
            # to the normal targeted-index / drift-repair path below, using
            # whatever _search this function already holds.

    # Targeted incremental indexing — only the actual diff. Note: this MUST
    # run before the drift safety net below, otherwise the safety net
    # would fire after every sync that added notes (notes table briefly has
    # more rows than notes_vec until index_note runs).
    _apply_targeted_index(sync_result)

    # Final safety net: if drift remains after targeted updates, repair only
    # the delta. NEVER index_all() here — a 1-row drift used to trigger a
    # full-corpus re-embed (~500 CPU-s / 11 GB, see plan 2026-08-10). Drift
    # here is routine, not exceptional: the __main__ hook paths sync_all()
    # without vec maintenance by design.
    if _search.has_index_delta():
        logger.warning("notes_vec inconsistent after targeted updates; repairing")
        repair = _search.repair_index()
        logger.info("Vector index repaired: embedded=%d orphans_deleted=%d",
                    repair["embedded"], repair["orphans_deleted"])
        return

    logger.info("Embeddings indexed (targeted: +%d ~%d -%d moved %d)",
                len(sync_result.added), len(sync_result.updated),
                len(sync_result.removed), len(sync_result.moved))


def _stamp_append(raw: bytes, span: tuple[int, int, int] | None, stamp: str,
                  previous_metadata: dict) -> str:
    """Change only the provenance scalar; keep the original YAML representation."""
    quoted = json.dumps(stamp, ensure_ascii=False)
    if span is None:
        eol = "\r\n" if raw.partition(b"\n")[0].endswith(b"\r") else "\n"
        header = eol.join(("---", f"written_by: {quoted}", "---", ""))
        return header + raw.decode("utf-8")
    start, end, _ = span
    original = raw[start:end].decode("utf-8")
    eol = "\r\n" if raw[:start].endswith(b"\r\n") else "\n"
    root = yaml.compose(original, Loader=yaml.SafeLoader)
    entries = root.value if isinstance(root, yaml.MappingNode) else []
    stamps = [(key, value) for key, value in entries if key.value == "written_by"]
    if len(stamps) > 1:
        raise ValueError("multiple written_by fields")
    if stamps:
        key, value = stamps[0]
        a, b = value.start_mark.index, value.end_mark.index
        if (a < key.end_mark.index or not isinstance(value, yaml.ScalarNode)
                or value.style in ("|", ">")):
            raise ValueError("cannot update written_by without changing YAML structure")
        suffix = re.search(r"\r?\n$", original[a:b])
        original = original[:a] + (" " if original[a-1:a] == ":" else "") + quoted + (
            suffix.group() if suffix else ""
        ) + original[b:]
    elif isinstance(root, yaml.MappingNode) and root.flow_style:
        pos = root.end_mark.index - 1
        separator = ", " if entries and not original[:pos].rstrip().endswith(",") else ""
        original = original[:pos] + separator + f"written_by: {quoted}" + original[pos:]
    else:
        original += f"written_by: {quoted}" + eol
    text = (raw[:start] + original.encode("utf-8") + raw[end:]).decode("utf-8")
    if load_frontmatter(text).metadata != {**previous_metadata, "written_by": stamp}:
        raise ValueError("cannot update written_by without changing other metadata")
    return text


def _append_log(vault_path: Path, action: str, path: str, title: str):
    """Append an operation, serializing first-header creation across notes."""
    log_file = vault_path / "log.md"
    with note_write_lock(vault_path, "log.md", reap_stale=False):
        with open(log_file, "a+", encoding="utf-8") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(
                    "# Vault Operation Log\n\n"
                    "| Date | Action | Path | Title |\n"
                    "|------|--------|------|-------|\n"
                )
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            f.write(f"| {timestamp} | {action} | {path} | {title} |\n")


# Categories hidden by default: stylistic, i.e. "could be nicer", never "is broken".
_LINT_STYLISTIC = ("orphans", "weak_links", "forward_refs",
                   "gist_too_long", "gist_equals_title")
_LINT_ALL = ("orphans", "weak_links", "broken_links", "forward_refs",
             "not_indexed", "scope_warnings", "type_drift",
             "gist_missing", "gist_too_long", "gist_equals_title")


def _render_lint_report(report: dict, verbose: bool) -> str:
    """Render VaultLinter.lint() output in one of two modes.

    The linter always computes EVERY category — `verbose` decides only which
    sections get printed. The counter line carries all counters in BOTH modes:
    that was the owner's condition for splitting the report at all (decision 4,
    2026-08-25) — stylistic findings may leave the body, never the header, or
    nobody ever sees them rot. Default prints the "mouth" (things actually
    broken); verbose adds the stylistic buckets that made a live report ~311
    lines, ~187 of them orphans and weak links.
    """
    s = report["summary"]
    lines = [
        "# Vault Lint Report",
        "",
        f"Total notes: {s['total_notes']}  |  "
        f"Audited: {s.get('audited_notes', s['total_notes'])}  |  "
        f"Orphans: {s['orphan_count']}  |  "
        f"Weak links: {s['weak_link_count']}  |  "
        f"Broken links: {s['broken_link_count']}  |  "
        f"Forward refs: {s.get('forward_ref_count', 0)}  |  "
        f"Not indexed: {s.get('not_indexed_count', 0)}  |  "
        f"Scope warnings: {s['scope_warning_count']}  |  "
        f"Type drift: {s['type_drift_count']}  |  "
        f"Gist missing: {s.get('gist_missing_count', 0)}  |  "
        f"Gist too long: {s.get('gist_too_long_count', 0)}  |  "
        f"Gist equals title: {s.get('gist_equals_title_count', 0)}  |  "
        f"Scope-folder mismatch: {s.get('scope_folder_mismatch_count', 0)}  |  "
        # Notes with no `valid_from`: the staleness check cannot read their age
        # and stays silent on them. Counted here so the silence is visible.
        f"Undated: {s.get('undated_count', 0)}  |  "
        f"DB orphans: {s.get('db_orphans_count', 0)}",
    ]

    if verbose and report.get("orphans"):
        lines.append(f"\n## Orphans (0 wiki-links) — {s['orphan_count']}")
        for i in report["orphans"]:
            lines.append(f"- `{i['path']}` — {i['title']}")
    if verbose and report.get("weak_links"):
        lines.append(f"\n## Weak Links (<2 wiki-links) — {s['weak_link_count']}")
        for i in report["weak_links"]:
            lines.append(f"- `{i['path']}` — {i['title']} ({i['link_count']} link)")
    if report.get("broken_links"):
        lines.append(f"\n## Broken Links — {s['broken_link_count']}")
        for i in report["broken_links"]:
            lines.append(f"- `{i['source']}` → [[{i['target']}]] (no matching note)")
    if verbose and report.get("forward_refs"):
        lines.append(f"\n## Forward Refs — {s.get('forward_ref_count', 0)}")
        for i in report["forward_refs"]:
            lines.append(f"- `{i['source']}` → [[{i['target']}]] (external or not created yet)")
    if report.get("not_indexed"):
        lines.append(f"\n## Not Indexed — {s.get('not_indexed_count', 0)}")
        for i in report["not_indexed"]:
            lines.append(
                f"- `{i['path']}` — on disk but absent from the index "
                f"(unparsable frontmatter? run brain_sync and read `failed`)"
            )
    if report.get("scope_warnings"):
        lines.append(f"\n## Scope Warnings (scope not in whitelist) — {s['scope_warning_count']}")
        for i in report["scope_warnings"]:
            lines.append(f"- `{i['path']}` — scope=`{i['scope']}` (see [[reference/scope-taxonomy]])")
    if report.get("type_drift"):
        lines.append(f"\n## Type Drift (folder ≠ note_type) — {s['type_drift_count']}")
        for i in report["type_drift"]:
            lines.append(
                f"- `{i['path']}` — type=`{i['actual_type']}`, "
                f"expected=`{i['expected_type']}` (set `allow_type_mismatch: true` to silence)"
            )
    if report.get("scope_folder_mismatch"):
        lines.append(
            f"\n## Scope-Folder Mismatch (папка ≠ frontmatter scope) — "
            f"{s.get('scope_folder_mismatch_count', 0)}"
        )
        for i in report["scope_folder_mismatch"]:
            lines.append(
                f"- `{i['path']}` — folder=`{i['folder_scope']}`, scope=`{i['note_scope']}`"
            )
    if report.get("db_orphans"):
        lines.append(f"\n## DB Orphans (строка в индексе, файла нет) — {s.get('db_orphans_count', 0)}")
        for i in report["db_orphans"]:
            lines.append(f"- `{i['path']}` — run brain_sync to reconcile")
    if report.get("gist_missing"):
        lines.append(f"\n## Gist Missing — {s['gist_missing_count']}")
        for i in report["gist_missing"]:
            lines.append(f"- `{i['path']}` — {i['title']}")
    if verbose and report.get("gist_too_long"):
        lines.append(f"\n## Gist Too Long (>{GIST_SOFT_LIMIT} chars) — {s['gist_too_long_count']}")
        for i in report["gist_too_long"]:
            lines.append(f"- `{i['path']}` — {i['title']} ({i['length']} chars)")
    if verbose and report.get("gist_equals_title"):
        lines.append(f"\n## Gist Equals Title — {s['gist_equals_title_count']}")
        for i in report["gist_equals_title"]:
            lines.append(f"- `{i['path']}` — {i['title']}")

    if not verbose and any(report.get(k) for k in _LINT_STYLISTIC):
        lines.append("\nStylistic findings hidden — call brain_lint(verbose=true) to list them.")
    if not any(report.get(k) for k in _LINT_ALL):
        lines.append("\nAll notes are well-connected.")
    return "\n".join(lines)


class WriteCommittedError(Exception):
    def __init__(self, revision: str, stages: tuple[str, ...]):
        self.revision = revision
        self.stages = stages
        super().__init__(revision, stages)


def _write_note_body_unlocked(rel_path: str, new_text: str, op: str, title: str) -> None:
    """Publish then sync/index. The caller holds the note lock throughout."""
    file_path = (_vault_path / rel_path).resolve()
    atomic_write_text(file_path, new_text)
    stages = []
    try:
        _append_log(_vault_path, op, rel_path, title)
    except Exception:
        logger.warning("Failed to append to vault log", exc_info=True)
        stages.append("log")
    try:
        _sync.sync_one(rel_path)
    except Exception:
        logger.warning("Note committed but note index update failed", exc_info=True)
        stages.append("note/index")
    else:
        try:
            parsed = parse_note(new_text)
            _search.index_note(rel_path, f"{parsed['title']}\n{parsed['body']}")
        except Exception:
            logger.warning("Note committed but vector update failed", exc_info=True)
            stages.append("vector")
    if stages:
        raise WriteCommittedError(note_revision(new_text.encode("utf-8")), tuple(stages))


class _GuardedWriteExit(Exception):
    pass


class _NotePublication:
    def __init__(self, path: str):
        self.path = path
        self.revision: str | None = None
        self.stages: tuple[str, ...] = ()

    def committed_message(self) -> str:
        path = self.path[:256] + ("…" if len(self.path) > 256 else "")
        return (f"Error: WRITE_COMMITTED_REPAIR_NEEDED: {path}; revision={self.revision}; "
                f"stages={','.join(self.stages)}. Do not retry; inspect disk and indexes.")

    def publish(self, text: str, op: str, title: str) -> TextContent | None:
        try:
            candidate = parse_note(text)
            # Match the JSON payloads that sync_one hands to Storage.upsert_note.
            json.dumps(candidate["tags"] or [])
            json.dumps(candidate["extra"] or {})
            if any(not isinstance(candidate[key], str) for key in ("title", "type", "scope")):
                raise TypeError("title, type and scope must be text")
            if any(candidate[key] is not None and not isinstance(candidate[key], str)
                   for key in ("valid_from", "valid_to")):
                raise TypeError("validity dates must be text or null")
        except (TypeError, ValueError, yaml.YAMLError, RecursionError):
            return TextContent(type="text", text="Error: non-indexable metadata")
        try:
            _write_note_body_unlocked(self.path, text, op, title)
        except WriteCommittedError as exc:
            self.revision, self.stages = exc.revision, exc.stages
            return TextContent(type="text", text=self.committed_message())
        except OSError:
            logger.warning("Atomic note publication failed", exc_info=True)
            return TextContent(type="text", text="Error: WRITE_NOT_COMMITTED: note publication failed")
        self.revision = note_revision(text.encode("utf-8"))
        return None


@contextmanager
def _guarded_note_lock(path: str):
    publication = _NotePublication(path)
    try:
        with note_write_lock(_vault_path, path, reap_stale=False):
            yield publication
    except NoteLockReleaseError as exc:
        logger.warning("Could not release guarded note lock", exc_info=True)
        if publication.revision is not None:
            publication.stages += ("lock-release",)
            raise _GuardedWriteExit(publication.committed_message()) from exc
        raise _GuardedWriteExit("Error: WRITE_NOT_COMMITTED: note lock release failed") from exc


def _write_note_body(rel_path: str, new_text: str, op: str, title: str) -> None:
    """Persist `new_text` to `rel_path` inside the vault, then log/sync/index.

    Per-note file lock serializes concurrent writes to the same path across
    processes. The lock covers FS write + DB sync + vec index so the three
    stay consistent under contention. Different notes do not block each other.

    `op` is one of "write", "append", "patch" (used in log only).
    """
    with note_write_lock(_vault_path, rel_path):
        _write_note_body_unlocked(rel_path, new_text, op, title)


def _write_counter(canonical: str, broken_before: int) -> str:
    """Build the trailing write-impact counter line appended to write-tool
    responses (FR2): wrote=1, broken_added = new broken outgoing links from this
    write (delta, clamped ≥0, includes dangling forward-refs), orphans_now =
    whole-vault orphan count (matches brain_lint). `broken_before` is the source's
    broken-outgoing count captured BEFORE the write.
    """
    broken_after = _storage.count_broken_outgoing(canonical)
    broken_added = max(0, broken_after - broken_before)
    orphans_now = _storage.count_orphans()
    return f"\n\n[counter] wrote=1 broken_added={broken_added} orphans_now={orphans_now}"


def _optional_write_counter(canonical: str, broken_before: int) -> str:
    try:
        return _write_counter(canonical, broken_before)
    except Exception:
        logger.warning("Write succeeded but the impact counter failed", exc_info=True)
        return ""


_DEDUP_GIST_MAX = 80
"""Сколько символов чужого гиста печатаем в подсказке (I-25)."""


def _dedup_line(*, title: str, gist: str, self_path: str) -> str:
    """The optional `[dedup]` hint appended to a brain_write response (I-25).

    Computed STRICTLY BEFORE the note is written: afterwards the note would be
    its own top-1 hit (§5.1). It is a warning, never a block — a duplicate
    check that could refuse a save would race the contradiction detector and
    break the "precision-first, never blocking" principle (§5.4). It also never
    starts with `Error: `: that prefix already means "the server refused" to
    hooks/brain-save-marker.sh:40, which would then skip the save marker.

    Any failure yields "" — the response simply carries no hint.
    """
    try:
        found = dedup_candidates(
            _search, _storage, title=title, gist=gist, self_path=self_path,
        )
        if not found:
            return ""
        # The marker changes what the author should DO: a live match means "do
        # not write this", a closed one means "write it, but say what it
        # supersedes". Rendered identically, the second reads as the first and
        # the needed note never gets written.
        parts = [
            f"{c['path']}{' [закрыта]' if c.get('closed') else ''} — "
            f"{' '.join((c.get('gist') or '').split())[:_DEDUP_GIST_MAX]}"
            for c in found
        ]
        return "\n\n[dedup] похоже на: " + "; ".join(parts)
    except Exception:
        logger.debug("dedup hint skipped", exc_info=True)
        return ""


_PROJECT_FIELDS = {
    "umbrella": {"type": "string", "description": "Parent scope. Omit = preserve, empty = clear."},
    "project_role": {"type": "string", "enum": ["standalone", "shared-library", "consumer", ""],
                     "description": "Sets card role; role argument is writer provenance. Omit = preserve, empty = clear."},
    "dependencies": {"type": "array", "items": {"type": "string"},
                     "description": "Scopes this project uses. Omit = preserve, [] = clear."},
    "dependents": {"type": "array", "items": {"type": "string"},
                   "description": "Scopes using this project. Omit = preserve, [] = clear."},
}


@app.list_tools()
async def list_tools() -> list[Tool]:
    tools = [
        Tool(name="brain_search", description="Search knowledge by meaning (hybrid: semantic + keyword). Returns most relevant notes.", inputSchema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language query"},
                "scope": {"type": "string", "description": "Project scope (e.g. 'beta', 'widgetcompare'). Includes global. Omit for all."},
                "limit": {"type": "integer", "default": 5},
                "mode": {
                    "type": "string",
                    "enum": ["preview", "gist"],
                    "default": "preview",
                    "description": "preview = full content snippet (legacy); gist = 1-line gist field (or first-paragraph fallback). Use gist for compact recall.",
                },
            },
            "required": ["query"],
        }),
        Tool(name="brain_read", description="Read a specific note by path (e.g. 'acme-net/decisions/beta.md'; project card: 'acme-net/acme-net.md')", inputSchema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path in vault"},
                "view": {"type": "string", "enum": ["outline", "section", "raw"]},
                "section": {"type": "string", "description": "Literal-first heading name for section view."},
                "heading_offset": {"type": "integer", "minimum": 0},
                "expected_revision": {"type": "string", "description": "Required with heading_offset."},
                "position": {"type": "object", "description": "Unchanged next_position from the previous page. Repeat path, view, and the original section selector (section or heading_offset with expected_revision), if used."},
            },
            "required": ["path"],
        }),
        Tool(name="brain_write", description="Create a knowledge note, or explicitly replace a matching revision.", inputSchema={
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "Your exact model ID as stated in your system prompt. Adapters may overwrite it; omitted = unknown."},
                "role": {"type": "string"},
                **_PROJECT_FIELDS,
                "path": {"type": "string", "description": "Relative path (e.g. 'wiki/dapper-patterns.md')"},
                "mode": {"type": "string", "enum": ["create", "replace"], "default": "create"},
                "expected_revision": {"type": "string", "description": "SHA-256 of exact note bytes; required only for replace."},
                "title": {"type": "string"},
                "body": {"type": "string", "description": "Markdown body only, no YAML frontmatter. Use [[wiki links]] for connections."},
                "note_type": {"type": "string", "enum": ["project", "wiki", "research", "decision", "user", "pattern", "mistake", "feedback", "reference"], "default": "wiki"},
                "scope": {"type": "string", "default": "global"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "gist": {"type": "string", "description": "1-line summary (≤100 chars recommended, hard limit 140). Required: a note without gist is rejected."},
                "valid_from": {"type": "string", "description": "ISO date when this became true"},
                "valid_to": {"type": "string", "description": "ISO date when this stopped being true (for superseded notes)"},
            },
            "required": ["path", "title", "body"],
        }),
        Tool(name="brain_append", description="Append to a named or revision-checked heading, or explicitly append at EOF.", inputSchema={
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "Your exact model ID as stated in your system prompt. Adapters may overwrite it; omitted = unknown."},
                "role": {"type": "string"},
                "path": {"type": "string", "description": "Relative path in vault"},
                "target": {"type": "string", "enum": ["section", "eof"], "default": "section"},
                "section": {"type": "string", "description": "Case-sensitive heading name; try literal before ATX shorthand."},
                "heading_offset": {"type": "integer", "minimum": 0, "description": "Heading byte offset from the note outline."},
                "expected_revision": {"type": "string", "description": "Required with heading_offset; SHA-256 of exact note bytes."},
                "content": {"type": "string", "description": "Markdown fragment to append at end of the section."},
                "create_if_missing": {"type": "boolean", "default": False, "description": "If true and section does not exist, create it at the end of the file."},
            },
            "required": ["path", "content"],
        }),
        Tool(name="brain_patch", description="Pinpoint edit of a note: replace a unique anchor in the BODY, and/or set frontmatter fields (gist, tags, valid_to, …). Body and fields are independent — pass either or both.", inputSchema={
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "Your exact model ID as stated in your system prompt. Adapters may overwrite it; omitted = unknown."},
                "role": {"type": "string"},
                **_PROJECT_FIELDS,
                "path": {"type": "string", "description": "Relative path in vault"},
                "anchor": {"type": "string", "description": "Exact substring to replace. Must be unique in the body. May span multiple lines. Never matches inside frontmatter."},
                "replacement": {"type": "string", "description": "New content. Empty string deletes the anchor."},
                # Frontmatter is reached ONLY through these named fields, never
                # through `anchor`. Letting an anchor match inside the YAML block
                # would be ambiguous (`gist:` occurs in bodies too) and would
                # break on quoting and folded values — while still producing a
                # file that parses, i.e. failing silently.
                "title": {"type": "string", "description": "New title. Empty = unchanged. Note: inbound [[links]] written as the OLD title stop resolving — the response lists them."},
                "note_type": {"type": "string", "description": "New type. Empty = unchanged."},
                "scope": {"type": "string", "description": "New scope. Empty = unchanged."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "New tags. Omit = unchanged, [] = clear."},
                "gist": {"type": "string", "description": "New gist. Omit = unchanged, empty = clear."},
                "valid_from": {"type": "string", "description": "ISO date the claim became true. Omit = unchanged, empty = clear."},
                "valid_to": {"type": "string", "description": "ISO date the claim stopped holding. Setting it in the past closes the note: it stays findable via brain_search but is no longer injected into prompts. Omit = unchanged, empty = clear."},
            },
            "required": ["path"],
        }),
        Tool(name="brain_context", description="Traverse knowledge graph from an entity. Returns connected facts at N hops depth. By default stops expansion at well-known hubs and high-in-degree nodes to prevent fan-out — pass include_hubs=true to disable.", inputSchema={
            "type": "object",
            "properties": {
                "entity": {"type": "string", "description": "Entity name to start from"},
                "depth": {"type": "integer", "default": 2, "description": "Max hops (1-3)"},
                "hub_threshold": {"type": "integer", "default": 20, "description": "Nodes with incoming-edge count ≥ this become terminals (not expanded). Set high (e.g. 999) to disable."},
                "include_hubs": {"type": "boolean", "default": False, "description": "If true, traverse through hubs anyway — mirrors pre-W2 behaviour."},
            },
            "required": ["entity"],
        }),
        Tool(name="brain_list", description="List notes in vault, optionally filtered by scope or type", inputSchema={
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "note_type": {"type": "string"},
                "strict": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true and scope is set, return ONLY notes in that scope (exclude the usual fallback to 'global'). Default false matches brain_list's usual behaviour of including global notes alongside scope-specific ones.",
                },
            },
        }),
        Tool(name="brain_status", description="Show vault and cached release status", inputSchema={
            "type": "object", "properties": {
                "bootstrap": {"type": "boolean", "default": False,
                              "description": "Only for user-facing brain-init: claim one pending update notice."},
            },
        }),
        Tool(name="brain_sync", description="Re-sync vault files to database (after manual edits)", inputSchema={
            "type": "object",
            "properties": {
                "full": {
                    "type": "boolean",
                    "default": False,
                    "description": "Rebuild EVERY embedding from scratch (minutes, high CPU). Only for a corrupted or stale vector index — normal syncs index just the diff.",
                },
            },
        }),
        Tool(name="brain_lint", description="Audit vault: broken references, files on disk missing from the index, scope warnings, type drift, missing gists. Stylistic findings are always counted in the header and listed only with verbose=true.", inputSchema={
            "type": "object",
            "properties": {
                "verbose": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also list stylistic findings (orphans, weak links, gist too long, gist equals title, forward refs).",
                },
            },
        }),
        Tool(
            name="brain_rename",
            description=(
                "Atomically rename a note and rewrite all inbound [[old]] "
                "wiki-link references to point at the new path. Use this "
                "instead of direct Edit + manual ref-fixing. Inbound refs are "
                "detected via the relations table; alias forms `[[old|alias]]` "
                "are preserved with the new path."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "old_path": {
                        "type": "string",
                        "description": "Existing vault-relative path (e.g. 'wiki/foo.md')",
                    },
                    "new_path": {
                        "type": "string",
                        "description": "New vault-relative path. Must not yet exist.",
                    },
                },
                "required": ["old_path", "new_path"],
            },
        ),
        Tool(
            name="brain_delete",
            description=(
                "Delete a note. Default `mode=safe` refuses if any inbound "
                "wiki-link references exist (lists them in the error). Use "
                "`mode=cascade` to replace inbound `[[X]]` with strikethrough "
                "stubs `~~X~~` and proceed with deletion."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "mode": {
                        "type": "string",
                        "enum": ["safe", "cascade"],
                        "default": "safe",
                    },
                },
                "required": ["path"],
            },
        ),
        Tool(
            name="brain_rotate_handoffs",
            description=(
                "Rotate stale `## Handoff YYYY-MM-DD` sections from project cards "
                "into archive/handoffs/<scope>-<date>[-<slug>].md. Keeps the N most-recent "
                "distinct dates inline; archives the rest with a compact `## Archive` index "
                "in the card. Idempotent — re-running without new handoffs is a no-op."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "model": {"type": "string", "description": "Your exact model ID as stated in your system prompt. Adapters may overwrite it; omitted = unknown."},
                    "role": {"type": "string"},
                    "scope": {
                        "type": "string",
                        "description": "Target project scope (e.g. 'symbiosis-brain'). Omit to auto-discover every project card across both layouts: <scope>/<scope>.md and legacy projects/*.md.",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": "Preview without writing files / mutating cards.",
                    },
                    "inline_days": {
                        "type": "integer",
                        "default": 2,
                        "description": "How many most-recent distinct handoff dates to keep inline (1-7).",
                    },
                },
            },
        ),
        Tool(
            name="brain_report",
            description=(
                "Vault health report: what memory actually surfaced and read, "
                "and what looks dead (archive candidates)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "window_days": {"type": "integer", "default": 30,
                                    "description": "Analysis window in days."},
                    "scope": {"type": "string",
                              "description": "Limit to one project scope."},
                    "top": {"type": "integer", "default": 10,
                            "description": "Rows per section."},
                    "full": {"type": "boolean", "default": False,
                             "description": "Print full lists instead of the capped default."},
                },
            },
        ),
    ]
    if feedback.enabled():
        for tool in tools:
            if tool.name in feedback.TOOLS:
                tool.inputSchema['properties']['feedback'] = feedback.SCHEMA.copy()
    return tools


# --- brain_write: frontmatter merge (I-13, §3.5) -----------------------------
# The tool's ARGUMENT names are not the frontmatter KEY names, and the gap is
# silent: the brain_write tool schema calls the note type `note_type` while the
# file calls it `type` (markdown_parser.merge_frontmatter's own docstring). A
# `"type" in arguments` check is therefore ALWAYS false, and without this
# mapping the type would never be taken from the call at all. Presence is
# checked by ARGUMENT name, merging and erasing
# work by KEY name. A new frontmatter-bearing argument of brain_write means a new
# line here — otherwise the field silently loses its link to the call.
ARG_TO_FM = {
    "note_type": "type",
    "scope": "scope",
    "tags": "tags",
    "gist": "gist",
    "valid_from": "valid_from",
    "valid_to": "valid_to",
    "umbrella": "umbrella",
    "project_role": "role",
    "dependencies": "dependencies",
    "dependents": "dependents",
}
# render_note always prints `type`/`scope` and needs a string, so neither can be
# erased: an empty argument means "not passed" -> the file's value, then the default.
NON_ERASABLE = ("note_type", "scope")
# "Present and empty" is the explicit-clear signal (I-13). Spelled out as a tuple
# so `x in EMPTY_VALUES` stays an equality test, not a truthiness test: `0` and
# `False` are legitimate values and must not be read as "clear this key".
EMPTY_VALUES = (None, "", [], {})


def _guard_body(body: str, previous: str = "") -> None:
    """Block newly introduced note headers, not thematic breaks or legacy text."""
    leading = body.lstrip()
    if not leading.startswith(("---", chr(0xfeff) + "---")):
        return
    raw = leading.replace("\r\n", "\n").encode("utf-8")
    try:
        span = frontmatter_span(raw)
    except ValueError:  # A single Markdown separator.
        return
    if not span:
        return
    start, end, after = span
    header = raw[:after].decode("utf-8").rstrip("\r\n")
    if (previous.lstrip().replace("\r\n", "\n") + "\n").startswith(header + "\n"):
        return
    if not leading.startswith(chr(0xfeff)):
        try:
            fields = yaml.safe_load(raw[start:end])
        except (yaml.YAMLError, ValueError, RecursionError):
            return
        if not isinstance(fields, dict) or not fields.keys() & {"title", "written_by", *ARG_TO_FM.values()}:
            return
    raise _GuardedWriteExit(
        "Error: nested frontmatter. Send Markdown only; pass metadata as tool arguments "
        "(note_type, scope, umbrella, project_role, dependencies, dependents). Fence YAML examples."
    )


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        return await _call_tool(name, arguments)
    except _GuardedWriteExit as exc:
        return [TextContent(type="text", text=str(exc))]


def _search_preview(note: dict, query: str) -> str:
    """Window an already selected note; never change the search or its gist."""
    body = note["content"]
    if len(body) <= 500:
        return body
    prefix = body[:500] + "..."
    terms = [word for word in re.findall(r"[^\W_]{4,}", query.lower())
             if word not in {"какой", "какая", "какие", "почему", "когда", "what", "when", "where", "which"}]
    if not terms:
        return prefix
    # Restrict the optional FTS lookup to this exact result, even across a concurrent update.
    match = 'content : (' + ' OR '.join(f'"{word}"' for word in terms[:32]) + ')'
    try:
        row = _storage._conn.execute("""
            SELECT snippet(notes_fts, 1, '', '', '', 48) FROM notes_fts
            WHERE notes_fts MATCH ? AND rowid = (
                SELECT rowid FROM notes WHERE path=? AND scope=? AND content=?
            )
        """, (match, note["path"], note["scope"], body)).fetchone()
    except sqlite3.Error:
        logger.debug("Preview window unavailable", exc_info=True)
        return prefix
    if not row or not row[0] or len(row[0]) > 500:
        return prefix
    start = body.find(row[0])
    if start < 0:
        return prefix
    # Surface a later marker alongside the match, not as a ruling on its meaning.
    later = None
    for marker in re.finditer(
        r"(?im)^[ \t#>*-]*(?:поправка|уточнение|исправление|отменено|заменено|clarification|correction|superseded)\b", body
    ):
        if marker.start() >= start + len(row[0]):
            if later is not None:
                # Several amendments: don't guess which one governs this match.
                return "> Multiple corrections; check the full note.\n…" + body[start:start + 500] + "…"
            later = marker.start()
    if later is None and start + len(row[0]) <= 500:
        return prefix
    window = body[start:start + 500]
    if later is not None and later >= start + 250:
        window = window[:250] + "…\n…" + body[later:later + 250]
    return "> Excerpt only; check the full note for corrections.\n…" + window + "…"


async def _call_tool(name: str, arguments: dict) -> list[TextContent]:
    if _ready is not None and not _ready.is_set():
        await _ready.wait()
    if _storage is None:
        return [TextContent(type="text", text="Error: server not initialized. Call _init() first.")]

    if name in feedback.TOOLS and 'feedback' in arguments:
        arguments = arguments.copy()
        feedback.record(_storage.db_path, arguments.pop('feedback'))

    if name == "brain_search":
        mode = arguments.get("mode", "preview")
        ctx = _log_ctx('mcp_search')
        receipt = []
        if ctx is not None:
            ctx = replace(ctx, receipt=receipt)
        results = _search.search(
            query=arguments["query"],
            scope=arguments.get("scope"),
            limit=arguments.get("limit", 5),
            mode=mode,
            # Q3: человек спросил ЯВНО — «хотя бы одно слово». Значение совпадает
            # с дефолтом search(), но стоит здесь буквой: границы режимов читаются
            # на месте вызова, а не выводятся из дефолта (§4.2).
            fts_mode=FTS_MODE_ANY,
            # A person asked for this one, so a closed note is an answer, not
            # noise: "there was a decision and it was superseded" is exactly
            # what someone searching their own memory needs to see. The hook
            # paths, which nobody asked, exclude them.
            include_closed=True,
            log_ctx=ctx,
        )
        event_id = receipt[0] if receipt else None
        labels = [''] * len(results)
        suffix = ''
        if results:
            if event_id is not None and feedback.enabled():
                labels = [feedback.label(_storage.db_path, event_id, i, hit['path'])
                          for i, hit in enumerate(results)]
            try:
                from symbiosis_brain import advisory
                from symbiosis_brain.search import _extract_fallback_gist
                candidates = results[:5]
                if mode != 'gist':
                    candidates = [dict(hit, gist=(hit.get('frontmatter') or {}).get('gist')
                                       or _extract_fallback_gist(hit['content'])) for hit in candidates]
                suggestion = advisory.advise(arguments['query'], candidates, db_path=_storage.db_path, event_id=event_id)
                if suggestion and 1 <= suggestion <= len(results):
                    suffix += f'\nLaya: consider #{suggestion}. Verify applicability; original order retained.'
            except Exception:
                logger.debug('Optional search advice unavailable', exc_info=True)
        output_parts = []
        if mode == "gist":
            # Compact line-per-hit format
            scope_label = arguments.get("scope") or "all"
            if not results:
                return [TextContent(type="text", text="")]
            header = f"[memory: {len(results)} hits, scope={scope_label}]"
            lines = [header]
            for note, label in zip(results, labels):
                gist = note.get("gist", "")
                lines.append(f"- {note['path']} — {gist}{label}")
            return [TextContent(type="text", text="\n".join(lines) + suffix)]
        # Only explicit MCP previews may expose matching body text.
        for note, label in zip(results, labels):
            warning = _temporal.staleness_warning(note)
            header = f"### {note['title']} ({note['path']}){label}"
            if warning:
                header += f"\n> {warning}"
            snippet = _search_preview(note, arguments["query"])
            output_parts.append(f"{header}\n\n{snippet}")
        if not output_parts:
            return [TextContent(type="text", text="No results found.")]
        return [TextContent(type="text", text="\n\n---\n\n".join(output_parts) + suffix)]

    elif name == "brain_read":
        _read_t0 = time.perf_counter()
        if "view" in arguments:
            try:
                page, path = read_page(_vault_path, arguments)
            except ReadError as exc:
                return [TextContent(type="text", text=f"Error: {exc}")]
            if (ctx := _log_ctx("mcp_read")) is not None:
                retrieval_log.record_read(ctx, note_path=path,
                                          latency_ms=int((time.perf_counter() - _read_t0) * 1000))
            return [TextContent(type="text", text=page)]
        if {"section", "heading_offset", "expected_revision", "position"} & arguments.keys():
            return [TextContent(type="text", text="Error: read selectors require an explicit view")]
        note = _storage.get_note(arguments["path"])
        _read_ms = int((time.perf_counter() - _read_t0) * 1000)
        _ctx = _log_ctx("mcp_read")
        if _ctx is not None:
            if note:
                retrieval_log.record_read(
                    _ctx, note_path=arguments["path"], latency_ms=_read_ms)
            else:
                # A miss is not a read of a note, so it cannot go through
                # record_read (which always writes one hit row, I-4). It is
                # still an event: the early exit is logged with n_returned=0
                # and no hit rows, otherwise "searched and found nothing" is
                # indistinguishable from "did not search" (I-4).
                retrieval_log.record(
                    _ctx, query=arguments["path"], scope=None, mode="read",
                    fts_mode=None, hits=[], latency_ms=_read_ms,
                    vec_enabled=False,
                )
        if not note:
            missing = f"Note not found: {arguments['path']}"
            return [TextContent(type="text", text=missing if fits_text(missing) else "Error: invalid read path")]
        warning = _temporal.staleness_warning(note)
        text = f"# {note['title']}\n"
        text += f"type: {note['note_type']} | scope: {note['scope']} | tags: {', '.join(note['tags'])}\n"
        if warning:
            text += f"> {warning}\n"
        text += f"\n{note['content']}"
        return [TextContent(type="text", text=text if fits_text(text) else READ_TOO_LARGE)]

    elif name == "brain_write":
        # Presence of a key is decided on the RAW `arguments`, BEFORE any
        # .get(..., default): the server substitutes note_type/scope defaults a few
        # lines below, so after a .get() "the caller passed scope=global" and "the
        # caller passed nothing" are indistinguishable (§3.5, I-13).
        incoming = {
            ARG_TO_FM[a]: arguments[a]
            for a in ARG_TO_FM
            if a in arguments and not (a in NON_ERASABLE and arguments[a] in EMPTY_VALUES)
        }
        # Present-and-empty is TWO actions at once: the key is NOT written (absent
        # from extra_fm) AND it is NOT rescued (it IS in `incoming`, so
        # merge_frontmatter drops it). Either half alone leaves `valid_from: ""` in
        # the file or resurrects the old value.
        extra_fm = {
            ARG_TO_FM[k]: arguments[k]
            for k in ("gist", "valid_from", "valid_to", *_PROJECT_FIELDS)
            if k in arguments and arguments[k] not in EMPTY_VALUES
        }
        # Provenance stamp (I-12, §3.2): an ordinary frontmatter key riding in
        # `extra_frontmatter`, which render_note merges AFTER `preserved` — that
        # ordering IS the mechanism that overwrites the previous signature.
        # merge_frontmatter never returns `written_by`, so "not stamped here" would
        # mean "provenance erased". Exactly one call per tool invocation.
        extra_fm["written_by"] = provenance.written_by_value(
            app, model=arguments.get("model"), role=arguments.get("role"),
        )

        mode = arguments.get("mode", "create")
        revision = arguments.get("expected_revision")
        if mode not in ("create", "replace"):
            return [TextContent(type="text", text="Error: invalid write mode")]
        if mode == "create" and "expected_revision" in arguments:
            return [TextContent(type="text", text="Error: create does not accept expected_revision")]
        if mode == "replace" and (not isinstance(revision, str) or
                                  not re.fullmatch(r"[0-9a-f]{64}", revision)):
            return [TextContent(type="text", text="Error: replace requires a SHA-256 expected_revision")]
        try:
            rel_path, file_path = managed_note_path(_vault_path, arguments["path"])
        except (OSError, ValueError) as e:
            return [TextContent(type="text", text=f"Error: {e}")]
        with _guarded_note_lock(rel_path) as publication:
            try:
                rel_path, file_path = managed_note_path(_vault_path, rel_path)
                is_new = not file_path.exists()
                if not is_new and mode == "create":
                    return [TextContent(type="text", text=(
                        "Error: WRITE_CREATE_CONFLICT: note exists; use append, patch, or explicit replace"))]
                if is_new and mode == "replace":
                    return [TextContent(type="text", text="Error: note not found for replace")]
                preserved = {}
                preserved_bom = False
                if not is_new:
                    raw = file_path.read_bytes()
                    reject_nested_bom_header(raw)
                    preserved_bom = raw.startswith(b'\xef\xbb\xbf') and frontmatter_span(raw) is not None
                    if note_revision(raw) != revision:
                        return [TextContent(type="text", text="Error: WRITE_REVISION_CONFLICT: note changed")]
                    old = raw.decode("utf-8")
                    lines = old.lstrip().splitlines()
                    if lines and lines[0].rstrip() == "---" and not any(
                        line.rstrip() == "---" for line in lines[1:]
                    ):
                        raise ValueError("unclosed frontmatter")
                    old_post = load_frontmatter(old)
                    preserved = merge_frontmatter(old_post.metadata, incoming)
            except (OSError, ValueError, TypeError, yaml.YAMLError) as e:
                return [TextContent(type="text", text=f"Error: unreadable note or unparsable frontmatter ({type(e).__name__})")]
            _guard_body(arguments["body"], "" if is_new else old_post.content)
            md_content = render_note(
                title=arguments["title"],
                body=arguments["body"],
                # empty note_type/scope == not passed: they are NON_ERASABLE, so the
                # value comes from `preserved` and only then from the default
                note_type=arguments.get("note_type") or "wiki",
                scope=arguments.get("scope") or "global",
                tags=arguments.get("tags"),   # None = not passed, [] = clear (I-13)
                extra_frontmatter=extra_fm,   # never empty: it carries written_by
                preserved=preserved or None,
            )
            if preserved_bom:
                md_content = chr(0xfeff) + md_content
            try:
                warnings = validate_note(
                    path=rel_path, title=arguments["title"], body=arguments["body"],
                    frontmatter=load_frontmatter(md_content).metadata,
                    storage=_storage, vault_path=_vault_path, require_gist=True,
                    tool_name="brain_write",
                )
            except ValidationError as e:
                return [TextContent(type="text", text=f"Error: {e}")]
            canonical = rel_path.removesuffix(".md")
            broken_before = _storage.count_broken_outgoing(canonical)
            dedup_hint = _dedup_line(title=arguments["title"],
                                    gist=arguments.get("gist") or "", self_path=rel_path)
            publication.path = rel_path
            if error := publication.publish(md_content, "write", arguments["title"]):
                return [error]

        msg = f"Saved: {arguments['path']}"
        if warnings:
            msg += "\n\nwarnings: " + "; ".join(w.message for w in warnings)
        try:
            if is_new:
                note_count = _storage.count_notes()
                if note_count > 0 and note_count % 25 == 0:
                    msg += (f"\n\n(Vault has {note_count} notes."
                            " Consider reviewing for duplicates.)")
        except Exception:
            logger.warning("Write succeeded but the note-count hint failed", exc_info=True)
        msg += dedup_hint
        msg += _optional_write_counter(canonical, broken_before)
        return [TextContent(type="text", text=msg)]

    elif name == "brain_append":
        from symbiosis_brain.sections import (
            insert_section_block,
            SectionNotFoundError,
            SectionAmbiguousError,
        )

        target = arguments.get("target", "section")
        name = "section" in arguments
        offset = "heading_offset" in arguments
        revision = "expected_revision" in arguments
        create = "create_if_missing" in arguments
        if (target not in ("section", "eof")
                or (target == "eof" and (name or offset or revision or create))
                or (target == "section" and (name == offset or offset != revision or (offset and create)))):
            return [TextContent(type="text", text="Error: invalid append target arguments")]
        heading_offset = arguments.get("heading_offset")
        expected_revision = arguments.get("expected_revision")
        if offset and (type(heading_offset) is not int or heading_offset < 0
                       or not isinstance(expected_revision, str)
                       or not re.fullmatch(r"[0-9a-f]{64}", expected_revision)):
            return [TextContent(type="text", text="Error: heading offset requires a valid expected_revision")]

        try:
            rel_path, file_path = managed_note_path(_vault_path, arguments["path"])
        except (OSError, ValueError) as e:
            return [TextContent(type="text", text=f"Error: {e}")]

        # Read-modify-write must be atomic: hold the per-note lock for the
        # entire cycle so a concurrent append cannot read stale content and
        # clobber the first writer's changes.
        with _guarded_note_lock(rel_path) as publication:
            try:
                rel_path, file_path = managed_note_path(_vault_path, rel_path)
                raw = file_path.read_bytes()
            except FileNotFoundError:
                return [TextContent(type="text", text=f"Error: note not found: {rel_path}")]
            except (OSError, ValueError) as e:
                return [TextContent(type="text", text=f"Error: {e}")]
            if offset and note_revision(raw) != expected_revision:
                return [TextContent(type="text", text="Error: WRITE_REVISION_CONFLICT: note changed")]
            try:
                reject_nested_bom_header(raw)
                span = frontmatter_span(raw)
                body_offset = span[2] if span else 0
                post = load_frontmatter(raw.decode("utf-8"))
            except (ValueError, TypeError, yaml.YAMLError):
                return [TextContent(type="text", text="Error: unparsable note")]

            moment = datetime.now()
            stamp = provenance.written_by_value(
                app, moment.date(), model=arguments.get("model"), role=arguments.get("role"),
            )
            signature, separator, role = stamp.partition(" · ")
            footer = f"{signature} {moment:%H:%M}{separator}{role}"
            try:
                updated, selected = insert_section_block(
                    raw, body_offset=body_offset, section=arguments.get("section"),
                    heading_offset=heading_offset, eof=target == "eof",
                    create_if_missing=arguments.get("create_if_missing", False),
                    content=arguments["content"] + "\n\n*— " + footer + "*",
                )
                new_body = updated[body_offset:].decode("utf-8")
                new_text = _stamp_append(updated, span, stamp, post.metadata)
            except (ValueError, TypeError, yaml.YAMLError, SectionNotFoundError, SectionAmbiguousError) as e:
                return [TextContent(type="text", text=f"Error: {e}")]

            _guard_body(new_body, post.content)
            if new_links_introduced(post.content, new_body):
                try:
                    validate_note(
                        path=rel_path,
                        title=post.metadata.get("title", ""),
                        body=new_body,
                        frontmatter=dict(post.metadata),
                        storage=_storage,
                        vault_path=_vault_path,
                        require_gist=False,
                        tool_name="brain_append",
                    )
                except ValidationError as e:
                    return [TextContent(type="text", text=f"Error: {e}")]

            canonical = rel_path.removesuffix(".md")
            broken_before = _storage.count_broken_outgoing(canonical)
            publication.path = rel_path
            if error := publication.publish(new_text, "append", post.metadata.get("title", "")):
                return [error]
        label = "EOF" if target == "eof" else f"'{selected}'"
        msg = f"Appended to {label} in {arguments['path']}"
        msg += _optional_write_counter(canonical, broken_before)
        return [TextContent(type="text", text=msg)]

    elif name == "brain_patch":
        from symbiosis_brain.sections import (
            replace_anchor,
            AnchorNotFoundError,
            AnchorAmbiguousError,
        )

        try:
            rel_path, file_path = managed_note_path(_vault_path, arguments["path"])
        except (OSError, ValueError) as e:
            return [TextContent(type="text", text=f"Error: {e}")]

        # Body and frontmatter are two independent edits, either or both. They
        # cannot be confused: the body is reachable ONLY through `anchor`, a
        # field ONLY through its own named argument. `title` is not in
        # ARG_TO_FM (render_note takes it as its own parameter) but here it is
        # an ordinary frontmatter key — non-erasable for the same reason type
        # and scope are, since a note without one has no name.
        patch_fm = {**ARG_TO_FM, "title": "title"}
        patch_non_erasable = set(NON_ERASABLE) | {"title"}
        field_args = [a for a in patch_fm if a in arguments]
        has_body_edit = "anchor" in arguments and "replacement" in arguments
        if not has_body_edit and not field_args:
            return [TextContent(type="text", text=(
                "Error: nothing to patch — pass anchor+replacement to edit the "
                "body, or at least one field (title, note_type, scope, tags, "
                "gist, valid_from, valid_to, umbrella, project_role, dependencies, dependents), or both"))]
        if ("anchor" in arguments) != ("replacement" in arguments):
            return [TextContent(type="text", text=(
                "Error: anchor and replacement go together — one without the "
                "other is not an edit"))]

        # Read-modify-write must be atomic: hold the per-note lock for the
        # entire cycle so a concurrent patch cannot read stale content and
        # clobber the first writer's changes (mirrors brain_append).
        with _guarded_note_lock(rel_path) as publication:
            try:
                rel_path, file_path = managed_note_path(_vault_path, rel_path)
                raw = file_path.read_text(encoding="utf-8")
                reject_nested_bom_header(raw.encode("utf-8"))
            except FileNotFoundError:
                return [TextContent(type="text", text=f"Error: note not found: {rel_path}")]
            except (OSError, ValueError) as e:
                return [TextContent(type="text", text=f"Error: {e}")]
            post = load_frontmatter(raw)
            previous_title = str(post.metadata.get("title") or "")
            new_body = post.content
            if has_body_edit:
                try:
                    new_body = replace_anchor(
                        post.content,
                        arguments["anchor"],
                        arguments["replacement"],
                    )
                except AnchorNotFoundError as e:
                    return [TextContent(type="text", text=f"Error: {e}")]
                except AnchorAmbiguousError as e:
                    return [TextContent(type="text", text=f"Error: {e}")]

            # Applied BEFORE validation so the checks see the note as it will be
            # written, not as it was. "Present and empty means clear" is not
            # restated here: EMPTY_VALUES and NON_ERASABLE are the same objects
            # brain_write uses, because two sets of rules for one semantic drift
            # apart, and drift apart quietly (I-13).
            for arg in field_args:
                value = arguments[arg]
                key = patch_fm[arg]
                if value in EMPTY_VALUES:
                    if arg in patch_non_erasable:
                        continue                      # empty == not passed
                    post.metadata.pop(key, None)
                else:
                    post.metadata[key] = value

            _guard_body(new_body, post.content)
            if new_links_introduced(post.content, new_body):
                try:
                    validate_note(
                        path=rel_path,
                        title=post.metadata.get("title", ""),
                        body=new_body,
                        frontmatter=dict(post.metadata),
                        storage=_storage,
                        vault_path=_vault_path,
                        require_gist=False,
                        tool_name="brain_patch",
                    )
                except ValidationError as e:
                    return [TextContent(type="text", text=f"Error: {e}")]

            post.content = new_body
            # Provenance (I-12, §3.2): into post.metadata BEFORE
            # frontmatter.dumps, inside the lock we already hold. Mirrors
            # brain_append.
            post.metadata["written_by"] = provenance.written_by_value(
                app, model=arguments.get("model"), role=arguments.get("role"),
            )
            new_text = frontmatter.dumps(post) + "\n"
            if raw.startswith(chr(0xfeff)):
                try:
                    bom_frontmatter = frontmatter_span(raw.encode("utf-8")) is not None
                except ValueError:
                    bom_frontmatter = False
                if bom_frontmatter:
                    new_text = chr(0xfeff) + new_text
            canonical = rel_path.removesuffix(".md")
            broken_before = _storage.count_broken_outgoing(canonical)
            publication.path = rel_path
            if error := publication.publish(new_text, "patch", post.metadata.get("title", "")):
                return [error]

        msg = f"Patched {arguments['path']}"
        # Renaming the title is the one field change with a blast radius:
        # [[links]] resolve by title as well as by path, so every inbound link
        # written as the OLD title stops resolving. brain_rename rewrites
        # inbound refs when a PATH moves; nothing does that for a title, so the
        # least we can do is say which notes just lost their link — a count
        # would report that a problem exists while withholding where it is.
        new_title = str(post.metadata.get("title") or "")
        try:
            if previous_title and new_title != previous_title:
                was = previous_title.strip().lower()
                broken_by_rename = sorted({
                    rel["from_name"]
                    for rel in _storage.get_relations(canonical, "incoming")
                    if (rel.get("raw_target") or "").replace(r"\|", "|")
                       .split("|", 1)[0].strip().lower() == was
                })
                if broken_by_rename:
                    shown = ", ".join(broken_by_rename[:5])
                    more = len(broken_by_rename) - 5
                    msg += (f"\n\nwarning: {len(broken_by_rename)} inbound link(s) "
                            f"were written as [[{previous_title}]] and no longer "
                            f"resolve: {shown}")
                    if more > 0:
                        msg += f", and {more} more"
        except Exception:
            logger.warning("Patch succeeded but the inbound-link hint failed", exc_info=True)
        msg += _optional_write_counter(canonical, broken_before)
        return [TextContent(type="text", text=msg)]

    elif name == "brain_context":
        _ctx_t0 = time.perf_counter()
        result = _graph.traverse(
            start=arguments["entity"],
            max_depth=min(arguments.get("depth", 2), 3),
            hub_threshold=arguments.get("hub_threshold", 20),
            include_hubs=arguments.get("include_hubs", False),
        )
        _ctx_ms = int((time.perf_counter() - _ctx_t0) * 1000)
        # One call covers both outcomes: n_returned carries the neighbour
        # count, so the "no connections found" early exit below is logged as 0
        # without a second branch (I-4). No hit rows at all — brain_context
        # returns a graph, not notes (§2.1, row 3).
        _ctx = _log_ctx("mcp_context")
        if _ctx is not None:
            retrieval_log.record_context(
                _ctx, entity=arguments["entity"],
                n_returned=len(result["neighbors"]), latency_ms=_ctx_ms,
            )
        if not result["neighbors"]:
            return [TextContent(type="text", text=f"No connections found for '{arguments['entity']}'")]
        lines = [f"## Graph context for: {result['start']}\n"]
        hub_names: list[str] = []
        for n in result["neighbors"]:
            marker = " [HUB]" if n.get("is_hub") else ""
            name = n["name"]
            if name.startswith("broken:"):
                display = f"(broken) {name.removeprefix('broken:')}"
            else:
                display = name
            lines.append(f"- {'  ' * (n['depth'] - 1)}[d={n['depth']}] {display}{marker}")
            if n.get("is_hub"):
                hub_names.append(name)
        lines.append(f"\n### Edges ({len(result['edges'])})")
        for e in result["edges"]:
            if e.get("broken"):
                display = e.get("label") or e["to"].removeprefix("broken:")
                target = f"(broken) {display}"
            elif e.get("label"):
                target = f"{e['to']} ({e['label']})"
            else:
                target = e["to"]
            lines.append(f"- {e['from']} --{e['type']}--> {target}")
        if hub_names and not arguments.get("include_hubs", False):
            lines.append(
                f"\n_Filtered {len(hub_names)} hub(s) to prevent fan-out: "
                f"{', '.join(hub_names)}. Pass include_hubs=true to expand through them._"
            )
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "brain_list":
        notes = _storage.list_notes(
            scope=arguments.get("scope"),
            note_type=arguments.get("note_type"),
            strict=arguments.get("strict", False),
        )
        if not notes:
            return [TextContent(type="text", text="No notes found.")]
        lines = [f"- **{n['title']}** ({n['path']}) [{n['note_type']}, {n['scope']}]" for n in notes]
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "brain_status":
        notes = _storage.list_notes()
        entities = _storage.list_entities()

        # WAL size on disk
        db_path = _vault_path / ".index" / "brain.db"
        wal_path = db_path.parent / (db_path.name + "-wal")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0

        # Pending checkpoint frames — PASSIVE doesn't block writers
        try:
            cp = _storage._conn.execute(
                "PRAGMA wal_checkpoint(PASSIVE)"
            ).fetchone()
            log_frames = cp[1] if cp and len(cp) >= 2 and cp[1] is not None else 0
            checkpointed = cp[2] if cp and len(cp) >= 3 and cp[2] is not None else 0
            pending_frames = max(0, log_frames - checkpointed)
        except Exception:
            pending_frames = -1  # unknown

        # Index drift
        n_notes = len(notes)
        drift = vector_drift(_storage._conn) if _search._vec_enabled else None
        if drift is not None:
            n_notes, n_vec = drift
            in_sync = "yes" if n_notes == n_vec else f"no (drift {abs(n_notes-n_vec)})"
        else:
            n_vec = 0
            in_sync = "n/a (vector disabled)"

        text = f"Vault: {_vault_path}\n"
        text += f"Notes: {len(notes)}\n"
        text += f"Entities: {len(entities)}\n"
        text += f"Vector index: {'enabled' if _search._vec_enabled else 'disabled (FTS only)'}\n"
        text += f"Ready: {'yes' if _ready is None or _ready.is_set() else 'initializing...'}\n"
        text += f"WAL size: {wal_bytes/1024:.1f} KB ({wal_bytes} bytes)\n"
        text += f"WAL pages pending: {pending_frames}\n"
        text += f"Vector index in sync: {in_sync} (notes={n_notes}, notes_vec={n_vec})\n"

        by_type: dict[str, int] = {}
        for n in notes:
            by_type[n["note_type"]] = by_type.get(n["note_type"], 0) + 1
        for t, count in sorted(by_type.items()):
            text += f"  {t}: {count}\n"
        runtime = release_status.current_runtime()
        release = release_status.read_release_status(runtime)
        text += f"Brain running version: {release.running_version}\n"
        text += f"Brain installed version: {release.installed_version}\nRelease check: {release.state}\n"
        if release.checked_at:
            text += f"Release metadata last checked: {release.checked_at}\n"
        if release.available_version:
            text += f"Latest eligible cached release: {release.available_version}\n"
        if release.guide_url:
            text += f"Update guide: {release.guide_url}\n"
        if arguments.get("bootstrap") is True:
            if release.state in {"never_checked", "offline", "stale", "guide_pending"}:
                release_status.start_refresh()
            if release_status.take_notice(runtime, channel="agent", status=release):
                text += f"Update notice: Symbiosis Brain {release.available_version} is available. {release.guide_url}\n"
        return [TextContent(type="text", text=text)]

    elif name == "brain_sync":
        sync_result = _sync.sync_all()
        if arguments.get("full"):
            logger.info("brain_sync full=true: full re-embed requested")
            with _reindex_lock(_storage.db_path):
                _search.index_all()
            repair = {"embedded": len(_storage.list_notes()), "orphans_deleted": 0}
        else:
            _apply_targeted_index(sync_result)
            repair = _search.repair_index()
        summary = {
            "added": len(sync_result.added),
            "updated": len(sync_result.updated),
            "removed": len(sync_result.removed),
            "moved": len(sync_result.moved),
            "skipped": sync_result.skipped,
            # Paths, not a count: a note that failed to parse is invisible in the
            # vault until somebody is told WHICH file to open (B5.1).
            "failed": [[rel_path, error] for rel_path, error in sync_result.failed],
            "repaired": repair,
        }

        # Stage-1 action-recall: keep action-rules.tsv fresh off the back of
        # the sync that just ran. Cheap (a handful of grep -E subprocess
        # calls) and fail-open — never let a compile hiccup fail brain_sync.
        try:
            from symbiosis_brain.action_rules import compile_action_rules
            compile_action_rules(_vault_path)
        except Exception:
            logger.warning("brain_sync: action-rules compile failed", exc_info=True)

        return [TextContent(type="text", text=f"Sync complete: {json.dumps(summary)}")]

    elif name == "brain_lint":
        report = _linter.lint()
        verbose = bool(arguments.get("verbose", False))
        return [TextContent(type="text", text=_render_lint_report(report, verbose))]

    elif name == "brain_rename":
        from symbiosis_brain.refactor import brain_rename as _brain_rename
        old_path = arguments["old_path"]
        new_path = arguments["new_path"]
        try:
            result = _brain_rename(
                old_path,
                new_path,
                storage=_storage,
                sync=_sync,
                vault_path=_vault_path,
                search=_search,
            )
        except (FileNotFoundError, FileExistsError) as e:
            return [TextContent(type="text", text=f"Error: {e}")]
        msg = f"Renamed {old_path} → {new_path}; rewrote {result['refs_rewritten']} ref(s) in {len(result['sources'])} source(s)"
        return [TextContent(type="text", text=msg)]

    elif name == "brain_delete":
        from symbiosis_brain.refactor import (
            brain_delete as _brain_delete,
            DeleteBlockedError,
        )
        path = arguments["path"]
        mode = arguments.get("mode", "safe")
        try:
            result = _brain_delete(
                path,
                mode=mode,
                storage=_storage,
                sync=_sync,
                vault_path=_vault_path,
                search=_search,
            )
        except DeleteBlockedError as e:
            return [TextContent(type="text", text=f"Error: {e}")]
        except FileNotFoundError as e:
            return [TextContent(type="text", text=f"Error: {e}")]
        msg = f"Deleted {path}"
        if result["sources_modified"]:
            msg += f"; rewrote {len(result['sources_modified'])} source(s) with stubs"
        return [TextContent(type="text", text=msg)]

    elif name == "brain_rotate_handoffs":
        from symbiosis_brain.rotation import rotate_handoffs, ConflictError
        scope = arguments.get("scope")
        dry_run = arguments.get("dry_run", False)
        inline_days = arguments.get("inline_days", 2)
        try:
            report = rotate_handoffs(
                vault=_vault_path,
                scope=scope,
                dry_run=dry_run,
                inline_days=inline_days,
                # One written_by_value() call per tool invocation (I-12): every
                # archive note this run creates carries the same stamp.
                written_by=provenance.written_by_value(
                    app, model=arguments.get("model"), role=arguments.get("role"),
                ),
            )
        except (ValueError, ConflictError) as e:
            return [TextContent(type="text", text=f"Error: {e}")]

        # After real rotation: re-sync affected files into brain DB and keep
        # notes_vec in step — sync_one alone leaves the new archive note
        # without a vector row (permanent count drift; the storm trigger).
        if not dry_run:
            for rel in list(report.archive_files_created) + list(report.bytes_freed_per_card):
                _sync.sync_one(rel)
                note = _storage.get_note(rel)
                if note is not None:
                    _search.index_note(rel, f"{note['title']}\n{note['content']}")

        payload = {
            "cards_processed": report.cards_processed,
            "cards_modified": report.cards_modified,
            "sections_archived": report.sections_archived,
            "archive_files_created": report.archive_files_created,
            "skipped": [{"card": s.card, "reason": s.reason} for s in report.skipped],
            "bytes_freed_per_card": report.bytes_freed_per_card,
            "dry_run": dry_run,
        }
        return [TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, indent=2))]

    elif name == "brain_report":
        # Imported inside the branch, like brain_rename's own `from
        # symbiosis_brain.refactor import brain_rename`: the module is only
        # needed when the tool is actually called.
        from symbiosis_brain import report as _report
        full = bool(arguments.get("full", False))
        data = _report.build_report(
            _storage,
            _vault_path,
            days=arguments.get("window_days", 30),
            scope=arguments.get("scope"),
            # top=None is "no cap" — the renderer can only print what it was given
            # (Р6.2 of cp-06).
            top=None if full else arguments.get("top", 10),
        )
        return [TextContent(type="text", text=_report.render_report(data, full=full))]

    return [TextContent(type="text", text=f"Unknown tool: {name}")]


# SDK input-validation errors may include the rejected value. Bound them too,
# without changing the validation or response conventions of the other tools.
_sdk_call_tool = app.request_handlers[types.CallToolRequest]


async def _bounded_read_request(request: types.CallToolRequest) -> types.ServerResult:
    result = await _sdk_call_tool(request)
    if (request.params.name == "brain_read" and isinstance(result.root, types.CallToolResult)
            and not fits_result(result.root)):
        return types.ServerResult(types.CallToolResult(
            content=[TextContent(type="text", text="Error: read response exceeded the limit")],
            isError=True,
        ))
    return result


app.request_handlers[types.CallToolRequest] = _bounded_read_request


def main():
    parser = argparse.ArgumentParser(description="Symbiosis Brain MCP Server")
    parser.add_argument("--vault", type=str, required=True, help="Path to vault directory")
    args = parser.parse_args()

    vault_path = Path(args.vault).expanduser().resolve()
    if not vault_path.exists():
        # Building a vault here masked the two likeliest causes — an unmounted
        # drive and a typo in --vault — as an empty memory: the session connects,
        # finds nothing, and the user reads that as a vault that lost its notes.
        # doctor makes it worse by starting a second serve against the live vault,
        # so a wrong path could be materialised by a routine health check. The
        # tree this used to build was not even usable: it had no
        # reference/scope-taxonomy.md, which every note write reads. Creating a
        # vault is setup's job; serve only opens one.
        raise SystemExit(
            f"vault not found: {vault_path}\n"
            "Run `symbiosis-brain setup claude-code` to create it, or check the "
            "--vault path — an unmounted drive looks exactly like this."
        )

    asyncio.run(_run_server(vault_path))


async def _run_server(vault_path: Path):
    _setup_logging(vault_path)
    global _ready
    _ready = asyncio.Event()

    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    watchdog = start_parent_watchdog(
        on_parent_death=lambda: loop.call_soon_threadsafe(shutdown_event.set)
    )

    async def _background_init():
        try:
            t0 = time.monotonic()
            await asyncio.to_thread(_init, vault_path)
            logger.info("init complete in %.1fs", time.monotonic() - t0)
        except Exception:
            logger.exception("Symbiosis Brain background init failed")
        finally:
            _ready.set()

    try:
        init_task = asyncio.create_task(_background_init())
        release_status.start_refresh()
        if sys.platform == "win32":
            from symbiosis_brain.update import tray_state

            tray_state.start(vault=vault_path, automatic=True)

        async with stdio_server() as (read_stream, write_stream):
            server_task = asyncio.create_task(
                app.run(
                    read_stream, write_stream, app.create_initialization_options()
                )
            )
            shutdown_task = asyncio.create_task(shutdown_event.wait())

            await asyncio.wait(
                [server_task, shutdown_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            for t in (server_task, shutdown_task, init_task):
                if not t.done():
                    t.cancel()

            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        server_task,
                        shutdown_task,
                        init_task,
                        return_exceptions=True,
                    ),
                    timeout=2.0,
                )
            except asyncio.TimeoutError:
                logger.warning("graceful shutdown timed out after 2s")
    finally:
        watchdog.stop()
        # stdio_server() is an anyio task group; its __aexit__ blocks on a
        # `while self._tasks` loop waiting for stdin_reader/stdout_writer.
        # On Windows Proactor loop those teardowns are known to hang
        # (cpython#89237). When watchdog fired (parent dead) there is no
        # client to receive any graceful response, so force-exit. SQLite
        # storage is configured with isolation_level=None (autocommit) +
        # PRAGMA journal_mode=WAL (see storage.py:14, 25), so os._exit is
        # safe — WAL handles crash recovery by design.
        if shutdown_event.is_set():
            import os as _os
            _os._exit(0)


if __name__ == "__main__":
    main()

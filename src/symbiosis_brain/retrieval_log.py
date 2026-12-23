"""Retrieval log (Stage 2): what memory actually surfaced, on every path.

Two tables in <vault>/.index/brain.db (I-1, I-2). This module owns the writer,
and its rules are all consequences of a measurement, not taste:

* its OWN connection with its OWN pragmas (§2.4 п. 1) — busy_timeout is 2 s
  against Storage's 30 s (storage.py:19) because the log gives up first, and
  wal_autocheckpoint=0 keeps the number of checkpointing connections at one
  (§12, risk 16: a second checkpointing writer is the WAL-Reset precondition);
* one short BEGIN IMMEDIATE transaction per event, never inside someone
  else's (§2.4 п. 2);
* no batching at all — `serve`'s shutdown path (`_run_server`) force-exits
  through `os._exit(0)` and a buffer would die with it (§2.4 п. 3);
* fail-open with a COUNTED skip (§2.4 п. 4): SQLITE_BUSY costs one retry and a
  counter, only a structural error disables the writer for the process, and
  the counter is persisted so `brain-cli report` — a different process — can
  still say how incomplete the log is.

Nothing here raises: `record`, `record_read`, `record_context` and `rotate`
swallow everything. Telemetry may cost a log line, never a recall.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger("symbiosis-brain.retrieval_log")

QUERY_LOG_MAX_CHARS = 2000
"""Hard cap on the logged query text (§12, risk 4: volume + privacy)."""

RETENTION_DAYS = 90
_BUSY_TIMEOUT_MS = 2000

SKIPPED_TOTAL_KEY = "retrieval_log_skipped_total"
"""schema_version key holding the cumulative, cross-process skip count."""

ROTATED_AT_KEY = "retrieval_log_rotated_at"
"""schema_version key with the ISO date of the last rotation. Written by the
CALLER (server._init), never here — see I-11."""

ENV_SWITCH = "SYMBIOSIS_BRAIN_RETRIEVAL_LOG"


# --- I-1 / I-2: DDL as five separate statements, never one script ------------
# `executescript` does an implicit COMMIT and would tear the migration's
# BEGIN IMMEDIATE apart (measured, §2.3). Kept here, next to the writer, so the
# columns and the INSERTs below cannot drift apart; storage.py imports the
# tuple for the migration (retrieval_log imports nothing from the package, so
# the direction is cycle-free).
RETRIEVAL_LOG_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS retrieval_event (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT    NOT NULL,                      -- ISO-8601 UTC, datetime.now(timezone.utc).isoformat()
    session_id    TEXT,                                  -- NULL для серверных путей: сервер sid не знает
    origin        TEXT    NOT NULL DEFAULT 'unknown',    -- 'main' | 'subagent' | 'unknown'
    source        TEXT    NOT NULL,                      -- см. таблицу §2.1
    tool          TEXT,                                  -- tool_name, спровоцировавший PreToolUse-путь; иначе NULL
    query         TEXT    NOT NULL DEFAULT '',           -- полный текст, обрезанный до QUERY_LOG_MAX_CHARS
    scope         TEXT,
    mode          TEXT,                                  -- 'preview' | 'gist' | 'read' | 'context'
    fts_mode      TEXT,                                  -- ЭФФЕКТИВНЫЙ режим: 'any' | 'all' | 'fallback_any'; запрошенный 'all_then_any' сюда не пишется никогда (§2.9)
    n_returned    INTEGER NOT NULL DEFAULT 0,
    dedup_dropped INTEGER NOT NULL DEFAULT 0,            -- сколько хитов срезал SeenStore
    vec_enabled   INTEGER NOT NULL DEFAULT 0,
    latency_ms    INTEGER,                               -- время самого поиска
    e2e_ms        INTEGER,                               -- хук-пути: от точки ПЕРЕД запуском `uv run` до момента формирования блока в python (§2.8); НЕ включает матчер action-rules и пролог bash
    client        TEXT,                                  -- 'claude-code/2.1.246' (сервер) | 'hook' (CLI-пути)
    query_kind    TEXT                                   -- v2 (2026-09-04): 'human' | 'service:<kind>' | 'n/a'; NULL = строку писал процесс старше столбца
)""",
    "CREATE INDEX IF NOT EXISTS idx_retrieval_event_ts     ON retrieval_event(ts)",
    "CREATE INDEX IF NOT EXISTS idx_retrieval_event_source ON retrieval_event(source)",
    """CREATE TABLE IF NOT EXISTS retrieval_hit (
    event_id  INTEGER NOT NULL,
    rank      INTEGER NOT NULL,                          -- 0-based, порядок выдачи агенту
    note_path TEXT    NOT NULL,                          -- текст, БЕЗ FK на notes
    score     REAL,                                      -- post-boost RRF (_score)
    in_both   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (event_id, rank)
)""",
    "CREATE INDEX IF NOT EXISTS idx_retrieval_hit_path ON retrieval_hit(note_path)",
)

_INSERT_EVENT = (
    "INSERT INTO retrieval_event ("
    " ts, session_id, origin, source, tool, query, scope, mode, fts_mode,"
    " n_returned, dedup_dropped, vec_enabled, latency_ms, e2e_ms, client,"
    " query_kind"
    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

_INSERT_HIT = (
    "INSERT INTO retrieval_hit (event_id, rank, note_path, score, in_both)"
    " VALUES (?, ?, ?, ?, ?)"
)

# Atomic increment without a read (§2.4 п. 4). UPSERT needs SQLite >= 3.24;
# the live build is 3.50.4 and `_init` logs its version once at the top of
# every start.
_UPSERT_SKIPPED = (
    "INSERT INTO schema_version (key, version) VALUES (?, ?)"
    " ON CONFLICT(key) DO UPDATE SET version = version + excluded.version"
)


@dataclass(frozen=True)
class LogContext:
    """Everything about an event that the writer cannot work out on its own.

    `session_id` and `origin` have no channel at all on the serve side (§2.5):
    an stdio MCP session has no session id, and nothing tells it whether the
    caller is a subagent. Guessing 'main' there would be a lie in the data, so
    the defaults stay NULL / 'unknown'.
    """

    source: str                      # 'mcp_search'|'mcp_read'|'mcp_context'|'hook_prompt'|'hook_pre_action'|'legacy_gist'
    db_path: Path
    session_id: str | None = None
    origin: str = "unknown"          # 'main'|'subagent'|'unknown'
    tool: str | None = None
    client: str | None = None
    started_at: float | None = None  # epoch seconds, for e2e_ms
    receipt: list[int] | None = None  # caller-owned, populated only for committed MCP searches


# --- process-wide state (§2.4 п. 4) -----------------------------------------
_conn: sqlite3.Connection | None = None
_conn_path: str | None = None
_disabled = False
_warned = False
_skipped = 0
_skipped_pending = 0
_env_enabled: bool | None = None


def is_enabled(config=None) -> bool:
    """Both switches at once (§2.7): env `off` beats whatever the file says.

    `config` is a PreActionConfig on the hook paths and None in `serve`, which
    has no config file. The env value is read once per process (I-5); anything
    other than `off` means `on`.
    """
    global _env_enabled
    if _env_enabled is None:
        _env_enabled = os.environ.get(ENV_SWITCH, "on").strip().lower() != "off"
    if not _env_enabled:
        return False
    if config is None:
        return True
    # CP-3 adds the field (I-6); the default keeps CP-2 honest either way.
    return bool(getattr(config, "retrieval_log_enabled", True))


def detect_origin(payload: dict | None) -> str:
    """'main' | 'subagent' | 'unknown' for a hook-path event (§2.5).

    The one working signal is a non-empty `agent_id` in the hook payload —
    measured live in the CP-3 preflight (review/preflight-step-b/README.md,
    2026-08-27): the hook DOES run for a tool call made from inside a subagent
    (Agent-tool sub-agent and workflow-subagent alike), and that payload
    carries `agent_id`/`agent_type`, while a main-session payload carries
    `agent_id: null`. `agent_type` is informational only (no DDL column).

    NOT by `CLAUDE_CODE_CHILD_SESSION`: a main session launched through the
    desktop/bridge carries that env var too, so the post-rollout smoke of
    2026-08-27 saw every main-session event labelled 'subagent' until this
    signal was dropped. NOT by session_id or transcript_path either: both are
    ALWAYS the parent's (same preflight). No payload at all means no channel,
    and that is 'unknown', not a guessed 'main' (the legacy `_gist_search`
    path, §2.1).
    """
    if not isinstance(payload, dict):
        return "unknown"
    agent_id = payload.get("agent_id")
    if isinstance(agent_id, str) and agent_id:
        return "subagent"
    return "main"


# --- Plan B (2026-09-04): the harness's own text in the prompt hook ---------
# A UserPromptSubmit payload carries whatever Claude Code put in the turn, and
# since the collegial format that is more often than not NOT a human prompt: a
# cross-session message, a task notification, an agent's report. Measured on
# 04.09 over the whole hook_prompt history (589 rows): 337 begin with one of
# the tags below. Those rows still MUST be written — an early exit in the shell
# hook means no search, no row, and no denominator for any recount — so the
# writer labels them instead. ONE list, and exactly the seven prefixes the
# 04.09 recount used, so that stored labels reproduce its numbers (61 of 1113
# baseline events).
# tools/eval_search.py imports the tuple: a second copy is how the previous
# list came to catch 95 of 337.
_SERVICE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("<cross-session-message", "cross-session"),
    ("<task-notification>", "task-notification"),
    ("<agent-message", "agent-message"),
    ("<teammate-message", "teammate-message"),
    ("<system-reminder>", "system-reminder"),
    ("<local-command-", "local-command"),
    ("[SYSTEM NOTIFICATION", "system-notification"),
)
SERVICE_QUERY_PREFIXES: tuple[str, ...] = tuple(p for p, _ in _SERVICE_PREFIXES)
"""Prefixes (matched at the START of the query, after lstrip) that mark a
hook_prompt row as harness plumbing rather than a human prompt."""

QUERY_KIND_HUMAN = "human"
QUERY_KIND_NA = "n/a"
PROMPT_SOURCES = ("hook_prompt", "legacy_gist")
"""The two sources whose `query` IS the prompt. `hook_pre_action` logs a tool
input and `mcp_*` an agent's own query — calling those 'human' would be a lie,
so they get 'n/a'. NULL is thereby left with exactly one meaning: the row was
written by a process older than the column."""


def is_user_prompt(prompt: str, payload: dict) -> bool:
    """UserPromptSubmit can also carry notifications or background-agent work."""
    return (
        isinstance(prompt, str)
        and bool(prompt.strip() or payload.get('attachments'))
        and not prompt.lstrip().startswith((*SERVICE_QUERY_PREFIXES,
                                           '[Cross-session idle notice]', '[Cross-session delivery notice]'))
        and payload.get('source') in (None, 'user')
        and not any(payload.get(k) is not None for k in ('agent_id', 'agent_type'))
    )


def classify_query(text) -> str:
    """'human' or 'service:<kind>' for a prompt text. Pure; never raises."""
    s = (text or "").lstrip()
    for prefix, kind in _SERVICE_PREFIXES:
        if s.startswith(prefix):
            return f"service:{kind}"
    return QUERY_KIND_HUMAN


def query_kind_for(source, query) -> str:
    """The `query_kind` column value for one event: classify prompt sources,
    'n/a' for everything else."""
    if source not in PROMPT_SOURCES:
        return QUERY_KIND_NA
    return classify_query(query)


RETRIEVAL_LOG_VERSION = 2
"""The schema_version['retrieval_log'] the DDL above describes. storage's
`_migrate_retrieval_log` runs RETRIEVAL_LOG_STATEMENTS below 1 and
`upgrade_to_v2` below 2 — the body lives here, next to the DDL it changes."""


def upgrade_to_v2(conn) -> int:
    """v1 → v2 (2026-09-04): add `query_kind`, label every row that has none.

    Runs INSIDE the caller's transaction (storage wraps it in BEGIN IMMEDIATE)
    and is idempotent: the ALTER happens only when the column is missing — a
    fresh v2 CREATE already has it — and the labelling touches only NULL rows,
    so a label set by hand or by an earlier run survives. Returns the number of
    rows labelled. Only `PRAGMA table_info` (a schema read) and ordinary DML are
    used — no journal_mode PRAGMA — so the busy handler covers every lock this
    takes.

    This runs ONCE per database (storage stamps version 2). Rows a writer
    older than the column inserts afterwards — a `serve` not yet restarted, a
    hook in the seconds between the rollout's two saves — come in as NULL and
    are labelled by the daily `rotate`, which shares `_label_null_rows`.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(retrieval_event)").fetchall()}
    if "query_kind" not in cols:
        conn.execute("ALTER TABLE retrieval_event ADD COLUMN query_kind TEXT")
    return _label_null_rows(conn)


def _label_null_rows(conn) -> int:
    """Label every row whose query_kind is NULL; 0 when the column does not
    exist yet (a v1 database before storage's migration — never ALTER from
    here, storage is the one schema authority). Caller owns the transaction."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(retrieval_event)").fetchall()}
    if "query_kind" not in cols:
        return 0
    rows = conn.execute(
        "SELECT id, source, query FROM retrieval_event WHERE query_kind IS NULL"
    ).fetchall()
    conn.executemany(
        "UPDATE retrieval_event SET query_kind = ? WHERE id = ?",
        [(query_kind_for(r[1], r[2]), r[0]) for r in rows],
    )
    return len(rows)


def skipped_count() -> int:
    """Events THIS process dropped since start (in-memory, §2.4 п. 4).

    Goes into coverage['skipped_process'] and nowhere else: in `brain-cli
    report` it is structurally always 0, which is why the persistent counter
    in schema_version exists (I-4, I-26).
    """
    return _skipped


# --- writer ------------------------------------------------------------------

def record(ctx: LogContext, *, query: str, scope: str | None, mode: str | None,
           fts_mode: str | None, hits: list[dict], latency_ms: int,
           vec_enabled: bool, dedup_dropped: int = 0, model_id: str | None = None) -> None:
    """One surfaced result set. Never raises.

    `hits` is the list the AGENT saw, not the raw pool (§2.9): rank is the
    0-based index in it, `_score` and `_in_both` are read straight off each
    hit. `fts_mode` is the EFFECTIVE mode ('any'|'all'|'fallback_any'); the
    requested 'all_then_any' never reaches the column (I-4).
    `vec_enabled` has no default on purpose — the column is NOT NULL and each
    path has exactly one legal source for it (I-4, I-7, I-8).
    """
    if not is_enabled():
        return
    _write_event(
        ctx,
        query=query, scope=scope, mode=mode, fts_mode=fts_mode,
        n_returned=len(hits or []), dedup_dropped=dedup_dropped,
        vec_enabled=vec_enabled, latency_ms=latency_ms, hits=_hit_rows(hits), model_id=model_id,
    )


def record_read(ctx: LogContext, *, note_path: str, latency_ms: int) -> None:
    """brain_read on an EXISTING note: exactly one hit, no search behind it.

    The NOT NULL columns are filled by the I-4 table: query = the requested
    path, mode = 'read', n_returned = 1, vec_enabled = 0 (the vector half was
    never asked anything), one hit row with score NULL and in_both 0.
    A MISS is not a read and does not come here — the branch logs it through
    `record(..., hits=[])` so that "searched and found nothing" stays
    distinguishable from "did not search" (I-4, brain_read's not-found branch).
    """
    if not is_enabled():
        return
    _write_event(
        ctx, query=note_path, scope=None, mode="read", fts_mode=None,
        n_returned=1, dedup_dropped=0, vec_enabled=False, latency_ms=latency_ms,
        hits=[(0, note_path, None, 0)],
    )


def record_context(ctx: LogContext, *, entity: str, n_returned: int,
                   latency_ms: int) -> None:
    """brain_context: no hit rows at all — it returns a graph, not notes
    (§2.1, row 3). n_returned carries the neighbour count, including 0 for
    brain_context's own early exit on an unknown entity."""
    if not is_enabled():
        return
    _write_event(
        ctx, query=entity, scope=None, mode="context", fts_mode=None,
        n_returned=n_returned, dedup_dropped=0, vec_enabled=False,
        latency_ms=latency_ms, hits=[],
    )


def close() -> None:
    """Flush point (в) of §2.4 п. 4, plus connection teardown.

    The hook entry points call this in `finally`; `serve` cannot rely on it
    (`_run_server`'s shutdown path force-exits through `os._exit(0)`), which is
    exactly why point (а) — the delta riding along with the next successful
    insert — carries the weight.
    """
    global _conn, _conn_path, _skipped_pending
    conn, path = _conn, _conn_path
    _conn, _conn_path = None, None
    if conn is not None:
        if _skipped_pending:
            try:
                conn.execute(_UPSERT_SKIPPED, (SKIPPED_TOTAL_KEY, _skipped_pending))
                _skipped_pending = 0
            except Exception:
                logger.debug("retrieval log: skip-counter flush failed", exc_info=True)
        try:
            conn.close()
        except Exception:
            pass
    if _skipped_pending and path:
        _flush_skipped(Path(path))


# --- internals ---------------------------------------------------------------

def _hit_rows(hits) -> list[tuple]:
    """(rank, note_path, score, in_both) per hit. A malformed hit is skipped,
    never fatal — rank stays the true position in the emitted list."""
    rows: list[tuple] = []
    for rank, h in enumerate(hits or []):
        if not isinstance(h, dict):
            continue
        raw = h.get("_score")
        try:
            score = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            score = None
        rows.append((rank, str(h.get("path") or ""), score, 1 if h.get("_in_both") else 0))
    return rows


def _connect(db_path: Path) -> sqlite3.Connection:
    """The writer's own connection, cached per process and per db file.

    check_same_thread=False: the process is multi-threaded — `_background_init`
    runs `_init` (indexing included) via `asyncio.to_thread` alongside the
    asyncio tool-call thread — and the write can come from either one.
    isolation_level=None:
    we drive the transaction ourselves. busy_timeout is 2 s against Storage's
    30 s — the log gives up first. wal_autocheckpoint=0 keeps checkpointing to
    the single Storage connection (§12, risk 16).
    """
    global _conn, _conn_path
    key = str(db_path)
    if _conn is not None and _conn_path == key:
        return _conn
    if _conn is not None:
        try:
            _conn.close()
        except Exception:
            pass
        _conn, _conn_path = None, None
    conn = sqlite3.connect(key, check_same_thread=False, isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    _conn, _conn_path = conn, key
    return conn


def _e2e_ms(started_at: float | None) -> int | None:
    """Hook paths only: from just before `uv run` to the moment the block is
    built (§2.8). NULL whenever the caller had nothing usable to pass."""
    if not started_at:
        return None
    try:
        delta = time.time() - float(started_at)
    except (TypeError, ValueError):
        return None
    return int(delta * 1000) if delta >= 0 else None


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _warn_once(fmt: str, *args) -> None:
    """First refusal of any kind warns exactly once, the rest is debug
    (§2.4 п. 4). Without the warning an incomplete log reads as a complete one."""
    global _warned
    if not _warned:
        _warned = True
        logger.warning(fmt, *args)
    else:
        logger.debug(fmt, *args)


def _count_skip(exc: BaseException) -> None:
    global _skipped, _skipped_pending
    _skipped += 1
    _skipped_pending += 1
    _warn_once("retrieval log: event skipped (%s)", exc)


def _disable(db_path: Path | None, exc: BaseException) -> None:
    """Structural error: it will not pass next time either, so stop trying for
    this process (§2.4 п. 4) — but count the loss and try to persist it."""
    global _disabled, _skipped, _skipped_pending
    _skipped += 1
    _skipped_pending += 1
    _disabled = True
    _warn_once("retrieval log disabled for this process: %s", exc)
    _flush_skipped(db_path)          # flush point (б), best-effort


def _flush_skipped(db_path: Path | None) -> None:
    """Points (б) and (в): push the delta out on a connection of its own.

    Deliberately NOT the cached one — at point (б) it may be the very handle
    that just failed. `schema_version` usually survives a failure that only
    touches the log tables, so this is worth one attempt; any error is
    swallowed and the delta is kept, never lost (§2.4 п. 4).
    """
    global _skipped_pending
    pending = _skipped_pending
    if not pending or db_path is None:
        return
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), check_same_thread=False,
                               isolation_level=None)
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute(_UPSERT_SKIPPED, (SKIPPED_TOTAL_KEY, pending))
        _skipped_pending -= pending
    except Exception:
        logger.debug("retrieval log: skip-counter flush failed", exc_info=True)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except Exception:
        pass


def _write_event(ctx: LogContext, *, query, scope, mode, fts_mode, n_returned,
                 dedup_dropped, vec_enabled, latency_ms, hits, model_id=None) -> None:
    """One event + its hits + (when non-empty) the skip delta, in ONE short
    BEGIN IMMEDIATE transaction (§2.4 п. 2, п. 4-а). Never raises."""
    global _skipped_pending
    if _disabled:
        return
    params = (
        datetime.now(timezone.utc).isoformat(),
        ctx.session_id or None,
        ctx.origin or "unknown",
        ctx.source,
        ctx.tool,
        (query or "")[:QUERY_LOG_MAX_CHARS],
        scope,
        mode,
        fts_mode,
        int(n_returned or 0),
        int(dedup_dropped or 0),
        1 if vec_enabled else 0,
        int(latency_ms) if latency_ms is not None else None,
        _e2e_ms(ctx.started_at),
        ctx.client,
        # Classified from the RAW query, before the cap above: a service prefix
        # sits at the head, so the cap would not matter, but the label must
        # describe what came in, not what was kept.
        query_kind_for(ctx.source, query),
    )
    for attempt in (0, 1):
        pending = 0
        try:
            conn = _connect(ctx.db_path)
            conn.execute("BEGIN IMMEDIATE")
            try:
                event_id = conn.execute(_INSERT_EVENT, params).lastrowid
                if ctx.source == "mcp_search":
                    # Sidecar works with existing v2 databases, including older rotators
                    # which do not enable SQLite foreign keys.
                    conn.execute("""CREATE TABLE IF NOT EXISTS retrieval_search (
                        event_id INTEGER PRIMARY KEY, model_id TEXT, laya_model TEXT,
                        scores TEXT, suggested_position INTEGER, elapsed_ms INTEGER
                    )""")
                    conn.execute("""CREATE TRIGGER IF NOT EXISTS delete_retrieval_search
                        AFTER DELETE ON retrieval_event BEGIN
                            DELETE FROM retrieval_search WHERE event_id=OLD.id;
                        END""")
                    conn.execute("INSERT INTO retrieval_search(event_id,model_id) VALUES (?,?)",
                                 (event_id, model_id))
                for rank, note_path, score, in_both in hits:
                    conn.execute(_INSERT_HIT, (event_id, rank, note_path, score, in_both))
                pending = _skipped_pending
                if pending:
                    conn.execute(_UPSERT_SKIPPED, (SKIPPED_TOTAL_KEY, pending))
                conn.execute("COMMIT")
            except Exception:
                _rollback(conn)
                raise
            if pending:
                _skipped_pending -= pending      # only after a successful COMMIT
            if ctx.source == "mcp_search" and ctx.receipt is not None:
                ctx.receipt.append(event_id)
            return
        except sqlite3.OperationalError as exc:
            if _is_busy(exc):
                # ONE retry, immediately: the transaction costs 1.22 ms and
                # busy_timeout has already done its 2 s ([отчёт 01, F27, F22]).
                if attempt == 0:
                    continue
                _count_skip(exc)
                return
            _disable(ctx.db_path, exc)           # no such table, bad schema, …
            return
        except Exception as exc:
            _disable(ctx.db_path, exc)
            return


def rotate(db_path: Path, *, days: int = RETENTION_DAYS) -> int:
    """Delete events older than `days`; return how many EVENTS went (I-11).

    Its own connection, opened and closed here, with the same pragmas as the
    writer (§2.4 п. 1). Deletes by AGE, never by row count. Never raises — the
    caller wraps it in try/except too, and both guards are needed: this one
    keeps the failure local, the caller's keeps _init alive (§2.6).
    Knows nothing about Storage or schema_version: the daily gate and the
    `retrieval_log_rotated_at` stamp belong to the caller.

    Second, separate transaction (2026-09-04): label rows whose `query_kind`
    is NULL — left by a writer older than the column, see upgrade_to_v2. It
    rides on the same daily gate because that is exactly the cadence such
    rows need: none should outlive a day of serve uptime. Its failure is
    swallowed like the deletion's and never changes the return value.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), check_same_thread=False,
                               isolation_level=None)
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "DELETE FROM retrieval_hit  WHERE event_id IN"
                " (SELECT id FROM retrieval_event WHERE ts < ?)",
                (cutoff,),
            )
            deleted = conn.execute(
                "DELETE FROM retrieval_event WHERE ts < ?", (cutoff,)
            ).rowcount
            conn.execute("COMMIT")
        except Exception:
            _rollback(conn)
            raise
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _label_null_rows(conn)
                conn.execute("COMMIT")
            except Exception:
                _rollback(conn)
                raise
        except Exception:
            logger.debug("retrieval log: labelling NULL query_kind rows failed", exc_info=True)
        return max(int(deleted or 0), 0)
    except Exception:
        logger.debug("retrieval log rotation failed", exc_info=True)
        return 0
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def record_advice(db_path: Path, event_id: int, *, model_id: str, scores: list[float],
                  position: int, elapsed_ms: int) -> None:
    """Attach scores in original order. Never recreate an expired search or block recall."""
    if not is_enabled():
        return
    try:
        uri = db_path.resolve().as_uri() + '?mode=rw'
        with closing(sqlite3.connect(uri, uri=True, timeout=0.05, isolation_level=None)) as db:
            db.execute('PRAGMA wal_autocheckpoint=0')
            db.execute('''UPDATE retrieval_search
                          SET laya_model=?, scores=?, suggested_position=?, elapsed_ms=?
                          WHERE event_id=? AND scores IS NULL''',
                       (model_id, json.dumps(scores, allow_nan=False), position, elapsed_ms, event_id))
    except (OSError, sqlite3.Error, ValueError):
        logger.debug('retrieval log: could not attach advice')


def stats(db_path: Path) -> dict:
    """Local read-only MCP aggregates. Never export query, path, client or session fields."""
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        empty = dict(used=0, stale=0, wrong=0)
        buckets = {name: dict(searches=0, rated=0, ratings=0, feedback=empty.copy())
                   for name in ('E5', 'Granite', 'other', 'unknown')}
        result = dict(searches=0, advised=0, changed_first=0, mean_advice_ms=None,
                      feedback=empty.copy(), suggestion_feedback=empty.copy(), by_model=buckets)
        if 'retrieval_event' not in tables:
            return result
        if 'retrieval_search' in tables:
            result['advised'], result['changed_first'], result['mean_advice_ms'] = db.execute(
                '''SELECT count(*), count(*) FILTER (WHERE suggested_position > 1), avg(elapsed_ms)
                   FROM retrieval_search WHERE suggested_position IS NOT NULL'''
            ).fetchone()
        # Both extensions are lazy. Keep legacy searches and unlabeled events in the
        # denominator; count a search once even when several of its hits were rated.
        searches = ('retrieval_search' if 'retrieval_search' in tables else
                    '(SELECT NULL AS event_id, NULL AS model_id, NULL AS suggested_position)')
        ratings = ('retrieval_feedback' if 'retrieval_feedback' in tables else
                   '(SELECT NULL AS event_id, NULL AS rank, NULL AS outcome)')
        rows = db.execute(f'''
            SELECT CASE
                WHEN s.model_id IS NULL OR trim(s.model_id)='' THEN 'unknown'
                WHEN s.model_id IN ('intfloat/multilingual-e5-small-int8',
                                    'intfloat/multilingual-e5-small', 'intfloat/multilingual-e5-large') THEN 'E5'
                WHEN s.model_id IN ('ibm-granite/granite-embedding-97m-multilingual-r2-int8',
                                    'ibm-granite/granite-embedding-97m-multilingual-r2') THEN 'Granite'
                ELSE 'other' END AS bucket,
                count(DISTINCT e.id), count(DISTINCT f.event_id),
                count(*) FILTER (WHERE f.outcome='used'),
                count(*) FILTER (WHERE f.outcome='stale'),
                count(*) FILTER (WHERE f.outcome='wrong'),
                count(*) FILTER (WHERE f.outcome='used' AND f.rank+1=s.suggested_position),
                count(*) FILTER (WHERE f.outcome='stale' AND f.rank+1=s.suggested_position),
                count(*) FILTER (WHERE f.outcome='wrong' AND f.rank+1=s.suggested_position)
            FROM retrieval_event e LEFT JOIN {searches} s ON s.event_id=e.id
            LEFT JOIN {ratings} f ON f.event_id=e.id AND f.outcome IN ('used','stale','wrong')
            WHERE e.source='mcp_search' GROUP BY bucket''')
        for name, count, rated, *values in rows:
            bucket = buckets[name]
            bucket.update(searches=count, rated=rated, ratings=sum(values[:3]))
            result['searches'] += count
            for outcome, total, suggested in zip(empty, values[:3], values[3:], strict=True):
                bucket['feedback'][outcome] = total
                result['feedback'][outcome] += total
                result['suggestion_feedback'][outcome] += suggested
        return result


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Export anonymous aggregate retrieval statistics')
    parser.add_argument('database', type=Path)
    print(json.dumps(stats(parser.parse_args().database)))

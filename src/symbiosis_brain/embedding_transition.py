"""MCP startup is the only publisher of a different vector model for a vault."""

import logging
import sqlite3
from contextlib import contextmanager

import numpy as np

from symbiosis_brain import search
from symbiosis_brain.search import LEGACY_BGE_MODEL, select_embedding_model
from symbiosis_brain.storage import Storage

logger = logging.getLogger(__name__)
_ROLLBACK_KEY = "embedding_legacy_bge_rollback"
_EDIT_KEY = search.TRANSITION_DIRTY_KEY
_EDIT_EVENTS = {
    "insert": ("INSERT ON notes", ("new.path",)),
    "delete": ("DELETE ON notes", ("old.path",)),
    "update": ("UPDATE OF path, title, content ON notes WHEN old.path IS NOT new.path "
               "OR old.title IS NOT new.title OR old.content IS NOT new.content", ("old.path", "new.path")),
}
_PROBE = "symbiosis-brain embedding model check"


class TransitionDeferred(RuntimeError):
    pass


def _target(state, requested: str | None, keep_bge: bool) -> tuple[str, bool]:
    stored, marker = state
    rollback = (keep_bge and requested == LEGACY_BGE_MODEL) or (
        stored == LEGACY_BGE_MODEL and marker == 1
    )
    target = select_embedding_model(stored if isinstance(stored, str) else None,
                                    requested, rollback=rollback)
    return target, rollback and target == LEGACY_BGE_MODEL


def _validated_vectors(vectors, count: int, dim: int) -> np.ndarray:
    rows = np.asarray(vectors, dtype=np.float32)
    if rows.shape != (count, dim) or not np.isfinite(rows).all() or not np.allclose(
        np.linalg.norm(rows, axis=1), 1.0, rtol=0, atol=1e-4
    ):
        raise TransitionDeferred("Model did not produce complete, finite, normalized vectors of the expected width.")
    return rows


def _track_edits(conn: sqlite3.Connection) -> None:
    # Use ordinary SQL so even a connection without sqlite-vec records edits.
    conn.execute("CREATE TABLE embedding_transition_edits (path TEXT PRIMARY KEY)")
    for event, (when, paths) in _EDIT_EVENTS.items():
        rows = ", ".join(f"({path})" for path in paths)
        conn.execute(f"""
            CREATE TRIGGER embedding_transition_{event} AFTER {when} BEGIN
                INSERT INTO embedding_transition_edits VALUES {rows} ON CONFLICT(path) DO NOTHING;
                INSERT INTO schema_version VALUES ('{_EDIT_KEY}', 1) ON CONFLICT(key) DO NOTHING;
            END
        """)


def _clear_edits(conn: sqlite3.Connection) -> None:
    for event in _EDIT_EVENTS:
        conn.execute(f"DROP TRIGGER embedding_transition_{event}")
    conn.execute("DROP TABLE embedding_transition_edits")
    conn.execute("DELETE FROM schema_version WHERE key=?", (_EDIT_KEY,))


def _recover_edits(storage: Storage) -> None:
    if "embedding_transition_edits" not in storage.list_tables():
        return
    conn = storage._conn
    search._load_vector_extension(conn)
    with storage.index_transition_timeout(), storage.transaction("IMMEDIATE"):
        if "notes_vec" in storage.list_tables():
            dirty = conn.execute("SELECT path FROM embedding_transition_edits").fetchall()
            conn.executemany("DELETE FROM notes_vec WHERE path=?", dirty)
        _clear_edits(conn)


@contextmanager
def invalidate_vectors_during_sync(storage: Storage):
    """Keep file/text sync available without exposing outdated vectors."""
    if "notes_vec" not in storage.list_tables():
        yield
        return
    conn = storage._conn
    try:
        search._load_vector_extension(conn)
    except (sqlite3.Error, ImportError, OSError, AttributeError):
        # Ordinary SQLite writers can record invalidation even without vec0.
        with storage.index_transition_timeout(), storage.transaction("IMMEDIATE"):
            if "embedding_transition_edits" not in storage.list_tables():
                _track_edits(conn)
        yield "sqlite-vec unavailable; restart after restoring the extension"
        return

    _recover_edits(storage)
    events = (
        ("insert", "INSERT ON main.notes", "new.path"),
        ("delete", "DELETE ON main.notes", "old.path"),
        # Leave the source row of a rename for move_vec, clearing any stale destination.
        ("update", "UPDATE OF path, title, content ON main.notes "
         "WHEN old.path IS NOT new.path OR old.title IS NOT new.title OR old.content IS NOT new.content", "new.path"),
    )
    installed = []
    try:
        for name, event, path in events:
            name = f"sync_vec_{name}"
            conn.execute(f"CREATE TEMP TRIGGER {name} AFTER {event} "
                         f"BEGIN DELETE FROM notes_vec WHERE path={path}; END")
            installed.append(name)
        yield
    finally:
        for name in installed:
            conn.execute(f"DROP TRIGGER temp.{name}")


def publish_model_transition(storage: Storage, requested: str | None, *, keep_bge: bool) -> bool:
    """Publish the verified snapshot or retain the old model without stale rows."""
    conn = storage._conn

    def state():
        return (storage.get_schema_version("embedding_model"), storage.get_schema_version(_ROLLBACK_KEY))

    def input_snapshot():
        return [tuple(row) for row in conn.execute("SELECT path, title, content FROM notes ORDER BY path")]

    _recover_edits(storage)
    current = state()
    target, rollback = _target(current, requested, keep_bge)
    if current == (target, 1 if rollback else None):
        return False
    search._load_vector_extension(conn)
    # Preflight before loading weights: an old attached WAL connection prevents
    # the switch even when idle. Repeat the fence after embedding, not during it.
    with storage.exclusive_index_transition():
        before = state()
        target, rollback = _target(before, requested, keep_bge)
        if before == (target, 1 if rollback else None):
            return False
        snapshot = input_snapshot()
        _track_edits(conn)

    try:
        dim = search._embedding_dim(target)
        try:
            _validated_vectors([search._embed_query(_PROBE, target)], 1, dim)
            texts = [f"{title}\n{content}" for _, title, content in snapshot] or [_PROBE]
            docs = _validated_vectors(search._embed_documents(texts, target), len(texts), dim)
        except TransitionDeferred:
            raise
        except Exception as exc:
            raise TransitionDeferred("Target embeddings unavailable; check the model, weights and free disk space.") from exc

        with storage.exclusive_index_transition():
            if before != state() or snapshot != input_snapshot():
                raise TransitionDeferred("The model or notes changed during the rebuild.")
            search.SearchEngine._recreate_vec_table(conn, dim)
            conn.executemany("INSERT INTO notes_vec (path, embedding) VALUES (?, ?)", (
                (path, embedding.tobytes()) for (path, _, _), embedding in zip(snapshot, docs)
            ))
            paths = {row[0] for row in conn.execute("SELECT path FROM notes_vec")}
            if paths != {row[0] for row in snapshot}:
                raise sqlite3.DatabaseError("Published paths differ from the verified snapshot")
            conn.execute("INSERT OR REPLACE INTO schema_version VALUES ('embedding_model', ?)", (target,))
            if rollback:
                conn.execute("INSERT OR REPLACE INTO schema_version VALUES (?, 1)", (_ROLLBACK_KEY,))
            else:
                conn.execute("DELETE FROM schema_version WHERE key=?", (_ROLLBACK_KEY,))
            _clear_edits(conn)
    finally:
        # Do not roll back invalidation with a failed publication. If another
        # writer blocks cleanup, its durable dirty marker gates readers until restart.
        try:
            _recover_edits(storage)
        except sqlite3.Error:
            logger.warning("Vector transition edit recovery deferred", exc_info=True)
    return True

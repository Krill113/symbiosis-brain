"""Optional agent judgments about exact search hits, not inferred reads or user votes."""
import logging
import os
import re
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from symbiosis_brain import retrieval_log

TOOLS = {'brain_search', 'brain_read', 'brain_write', 'brain_append', 'brain_patch', 'brain_status'}
SCHEMA = {
    'type': 'string',
    'description': 'Optional: used:REF if a prior search hit changed your action, stale:REF if superseded, '
                   'wrong:REF if inapplicable. Copy REF from a result label. Omit if unsure.',
}


def enabled() -> bool:
    return os.environ.get('SYMBIOSIS_BRAIN_FEEDBACK') == 'on' and retrieval_log.is_enabled()


def labels(db_path: Path, event: int, hits: list[dict]) -> list[str]:
    """Publish labels only after the whole batch commits. Never guess a hit on restart."""
    try:
        refs = [secrets.token_hex(5) for _ in hits]
        uri = db_path.resolve().as_uri() + '?mode=rw'
        with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as conn, conn:
            conn.execute('PRAGMA wal_autocheckpoint=0')
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('''CREATE TABLE IF NOT EXISTS retrieval_ref (
                ref TEXT PRIMARY KEY, event_id INTEGER NOT NULL, rank INTEGER NOT NULL,
                UNIQUE(event_id, rank))''')
            conn.execute('''CREATE TRIGGER IF NOT EXISTS retrieval_ref_delete
                AFTER DELETE ON retrieval_event BEGIN
                DELETE FROM retrieval_ref WHERE event_id=OLD.id; END''')
            inserted = conn.executemany('''INSERT INTO retrieval_ref(ref,event_id,rank)
                SELECT ?,h.event_id,h.rank FROM retrieval_hit h JOIN retrieval_event e ON e.id=h.event_id
                WHERE e.source='mcp_search' AND e.id=? AND h.rank=? AND h.note_path=?''',
                ((ref, event, rank, hits[rank]['path']) for rank, ref in enumerate(refs)))
            if inserted.rowcount != len(hits):
                conn.rollback()
                return [''] * len(hits)
        return [f' [ref:{ref}]' for ref in refs]
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).debug('Skipped optional search references', exc_info=True)
        return [''] * len(hits)


def record(db_path: Path, value: str) -> bool:
    """Best effort. Report success only after the rating commits."""
    if not isinstance(value, str) or not enabled():
        return False
    outcome, _, ref = value.partition(':')
    if outcome not in ('used', 'stale', 'wrong') or not re.fullmatch('[0-9a-f]{10}', ref):
        return False
    try:
        uri = db_path.resolve().as_uri() + '?mode=rw'
        with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as conn, conn:
            conn.execute('PRAGMA wal_autocheckpoint=0')
            conn.execute('BEGIN IMMEDIATE')
            hit = conn.execute('''SELECT h.event_id,h.rank FROM retrieval_ref r
                JOIN retrieval_hit h USING(event_id,rank) JOIN retrieval_event e ON e.id=h.event_id
                WHERE r.ref=? AND e.source='mcp_search' ''', (ref,)).fetchone()
            if hit is None:
                return False
            conn.execute('''CREATE TABLE IF NOT EXISTS retrieval_feedback (
                event_id INTEGER NOT NULL, rank INTEGER NOT NULL, outcome TEXT NOT NULL,
                PRIMARY KEY(event_id, rank))''')
            # Even older rotators that do not enable FK enforcement delete the ratings.
            conn.execute('''CREATE TRIGGER IF NOT EXISTS retrieval_feedback_delete
                AFTER DELETE ON retrieval_event BEGIN
                DELETE FROM retrieval_feedback WHERE event_id=OLD.id; END''')
            saved = conn.execute('''INSERT INTO retrieval_feedback(event_id,rank,outcome)
                VALUES (?,?,?) ON CONFLICT(event_id,rank) DO UPDATE SET outcome=excluded.outcome''',
                (*hit, outcome))
        return saved.rowcount == 1
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).debug('Skipped optional search feedback', exc_info=True)
        return False

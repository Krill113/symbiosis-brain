"""Optional agent judgments about exact search hits, not inferred reads or user votes."""
import logging
import os
import secrets
import sqlite3
from collections import OrderedDict
from pathlib import Path

from symbiosis_brain import retrieval_log

TOOLS = {'brain_search', 'brain_read', 'brain_write', 'brain_append', 'brain_patch', 'brain_status'}
SCHEMA = {
    'type': 'string',
    'description': 'Optional: used:REF if a prior search hit changed your action, stale:REF if superseded, '
                   'wrong:REF if inapplicable. Copy REF from a result label. Omit if unsure.',
}
# A client need not supply a chat ID. Keep only recent opaque references for this
# process. Never infer ownership from a path, recency, or a guessed session ID.
_recent: OrderedDict[str, tuple[Path, int, int, str]] = OrderedDict()


def enabled() -> bool:
    return os.environ.get('SYMBIOSIS_BRAIN_FEEDBACK') == 'on' and retrieval_log.is_enabled()


def label(db_path: Path, event: int, rank: int, path: str) -> str:
    ref = secrets.token_hex(5)
    _recent[ref] = (db_path, event, rank, path)
    if len(_recent) > 1024:
        _recent.popitem(last=False)
    return f' [ref:{ref}]'


def record(db_path: Path, value: str) -> None:
    """Best effort. A concurrent writer or expired reference must not block a note operation."""
    if not isinstance(value, str) or not enabled():
        return
    outcome, _, ref = value.partition(':')
    hit = _recent.get(ref)
    if outcome not in ('used', 'stale', 'wrong') or not hit or hit[0] != db_path:
        return
    _, event, rank, path = hit
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri()+'?mode=rw', uri=True, timeout=0.05)
        try:
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute('''CREATE TABLE IF NOT EXISTS retrieval_feedback (
                    event_id INTEGER NOT NULL, rank INTEGER NOT NULL, outcome TEXT NOT NULL,
                    PRIMARY KEY(event_id, rank))''')
                # Even older rotators that do not enable FK enforcement delete the ratings.
                conn.execute('''CREATE TRIGGER IF NOT EXISTS retrieval_feedback_delete
                    AFTER DELETE ON retrieval_event BEGIN
                    DELETE FROM retrieval_feedback WHERE event_id=OLD.id; END''')
                conn.execute('''INSERT INTO retrieval_feedback(event_id,rank,outcome)
                    SELECT h.event_id,h.rank,? FROM retrieval_hit h JOIN retrieval_event e ON e.id=h.event_id
                    WHERE e.source='mcp_search' AND e.id=? AND h.rank=? AND h.note_path=?
                    ON CONFLICT(event_id,rank) DO UPDATE SET outcome=excluded.outcome''',
                    (outcome, event, rank, path))
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).debug('Skipped optional search feedback', exc_info=True)

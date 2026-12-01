"""Bounded, read-only external recall after the ordinary prompt baseline."""
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import time


OPTIONAL_SECONDS = .18
WATCHDOG_SECONDS = .25
RESERVE_SECONDS = .35
_RENDER_RESERVE = .05


@dataclass
class Capture:
    vectors: list = field(default_factory=list)
    completed: bool = False


def enabled():
    return os.environ.get('SYMBIOSIS_BRAIN_CROSS_PROJECT') != '0'


def scope_matches(cwd, scope):
    from symbiosis_brain.scope_resolver import parse_marker
    if not isinstance(cwd,str) or not Path(cwd).is_absolute():
        return False
    try:
        directory=Path(cwd).resolve(strict=True)
        if not directory.is_dir():
            return False
        for parent in [directory,*directory.parents][:10]:
            card=parent/'CLAUDE.md'
            if card.is_file():
                marker=parse_marker(card)
                return bool(marker and marker.version==1 and marker.scope==scope and marker.status!='draft')
    except (OSError,ValueError,RuntimeError):
        pass
    return False


_SCOPE = re.compile(r'[a-z0-9][a-z0-9_-]*')
_BAD_PATH = re.compile(r'[<>:\x00-\x1f]' + '|'+re.escape(chr(92)))
_TYPES = frozenset({'project','wiki','research','decision','user','pattern','mistake','feedback','reference'})
_HEADER = '[external memory — verify before use]\n'


def _eligible(path, scope, kind, start, stop, current, excluded, now):
    if (scope in (current,'global') or not _SCOPE.fullmatch(scope) or kind not in _TYPES or kind in excluded
            or not path.endswith('.md') or any(not part or part.startswith('.') or part=='files' for part in path.split('/'))
            or _BAD_PATH.search(path)):
        return False
    def stamp(value):
        d=datetime.fromisoformat(value)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    try:
        return (start is None or stamp(start)<=now) and (stop is None or now<stamp(stop))
    except (ValueError,TypeError,OverflowError):
        return False


def _source(vault,path,revision):
    from symbiosis_brain.markdown_parser import parse_note
    src=vault/path
    if src.resolve(strict=True)!=src or not src.is_file():
        return None
    with src.open('rb') as f:
        raw=f.read(65_537)
    if len(raw)>65_536:
        return None
    text=raw.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
    if hashlib.sha256(text.encode()).hexdigest()[:16]!=revision:
        return None
    return parse_note(text)['body']


def hints(vault, scope, query, capture, visible, excluded, deadline):
    """Return a complete optional suffix, or nothing; caller owns its baseline."""
    if (not enabled() or not isinstance(scope,str) or not _SCOPE.fullmatch(scope) or scope=='global'
            or not capture.completed or time.monotonic()>=deadline or len(query)>4000):
        return ''
    from symbiosis_brain.search import SearchEngine
    from symbiosis_brain.storage import Storage

    now=datetime.now(timezone.utc)
    try:
        vault=vault.resolve(strict=True)
        # A trusted caller can grant the full physical vault. Unknown or
        # partial authorization must not run an unscoped query at all.
        grant = os.environ.get('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT')
        if not grant or not Path(grant).is_absolute() or Path(grant).resolve(strict=True) != vault:
            return ''
        db=vault/'.index/brain.db'
        if db.resolve(strict=True)!=db:
            return ''
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=0)) as c:
            lane_end=deadline-_RENDER_RESERVE
            if time.monotonic()>=lane_end:
                return ''
            c.set_progress_handler(lambda: int(time.monotonic()>=lane_end),100)
            c.execute('BEGIN')
            storage=Storage.from_readonly_connection(db,c)
            engine=SearchEngine(storage)
            if engine._vec_enabled:
                if len(capture.vectors) != 1:
                    return ''
                blob, model = capture.vectors[0]
                if not blob or len(blob)%4 or storage.get_schema_version('embedding_model') != model:
                    return ''
                engine._public_prompt_capture=(blob,model)
            # Match the public handler's five rows; gist decoration runs after ranking.
            hits=engine.search(query, limit=5, mode='gist', include_closed=True)
        lines=[]
        remaining=800-len(_HEADER.encode())
        for hit in hits:
            if time.monotonic()>=deadline:
                return ''
            path,rev=hit['path'],hit['content_hash']
            if (path in visible or not rev or not _eligible(path,hit['scope'],hit['note_type'],
                    hit['valid_from'],hit['valid_to'],scope,excluded,now) or _source(vault,path,rev) is None):
                continue
            # The ordinary local block likewise displays path and SearchEngine gist.
            gist=' '.join((hit.get('gist') or hit['title']).split())
            if not gist or any(ch in gist for ch in '<>') or any(ord(ch)<32 for ch in gist):
                continue
            line=f'- {path} — {gist}'
            size=len(line.encode())+bool(lines)
            if size<=remaining:
                lines.append(line)
                remaining-=size
                if len(lines)==2:
                    break
        return _HEADER+chr(10).join(lines) if lines and time.monotonic()<deadline else ''
    except (OSError,UnicodeError,sqlite3.Error,ImportError,ValueError,TypeError):
        return ''

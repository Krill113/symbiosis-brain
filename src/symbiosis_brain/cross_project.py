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


def authorized(vault: Path, shared_vault: str | Path | None) -> bool:
    """Use the trusted host binding unless the launcher supplied an explicit pin."""
    if not enabled():
        return False
    grant = os.environ.get('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT', shared_vault)
    if not grant:
        return False
    try:
        pin = Path(grant)
        return pin.is_absolute() and pin.resolve(strict=True) == vault.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return False


def _exclusions() -> tuple[set[str], tuple[str, ...]]:
    def entries(key: str) -> list[str]:
        raw = os.environ.get('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_' + key, '')
        return [part.strip() for part in raw.split(',')] if raw.strip() else []

    scopes = set(entries('SCOPES'))
    folders = [part.replace('\\', '/').removesuffix('/') for part in entries('FOLDERS')]
    if (any(not _SCOPE.fullmatch(scope) for scope in scopes)
            or any(_BAD_PATH.search(folder) or any(part in ('', '.', '..') for part in folder.split('/'))
                   for folder in folders)):
        raise ValueError('invalid cross-project exclusions')
    return scopes, tuple(os.path.normcase(folder + '/') for folder in folders)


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


def hints(vault, scope, query, capture, visible, excluded, deadline, *, shared_vault=None):
    """Return a complete optional suffix, or nothing; caller owns its baseline."""
    if (not enabled() or not isinstance(scope,str) or not _SCOPE.fullmatch(scope) or scope=='global'
            or not capture.completed or time.monotonic()>=deadline or len(query)>4000):
        return ''
    from symbiosis_brain.search import SearchEngine
    from symbiosis_brain.storage import Storage

    now=datetime.now(timezone.utc)
    try:
        vault=vault.resolve(strict=True)
        if not authorized(vault, shared_vault):
            return ''
        denied_scopes, denied_folders = _exclusions()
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
            folder_path = os.path.normcase(path)
            if (path in visible or not rev or hit['scope'] in denied_scopes or folder_path.startswith(denied_folders)
                    or not _eligible(path,hit['scope'],hit['note_type'],hit['valid_from'],hit['valid_to'],
                                     scope,excluded,now) or _source(vault,path,rev) is None):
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

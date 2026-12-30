"""Single offline lookup. One scoped JSON line, then at most one optional suffix."""
import json
import os
from pathlib import Path
import sys


def lookup(vault: Path, query: str, cwd: str | None, emit) -> None:
    from symbiosis_brain.retrieval_log import is_user_prompt
    from ..opencode.bootstrap import resolve_project
    from ..opencode.protocol import ContextRequest
    from ..opencode.worker import _service_factory

    if not is_user_prompt(query, {}) or not 15 <= len(query.strip()) <= 4000 or query.lstrip().startswith('/'):
        return
    db = vault / '.index' / 'brain.db'
    if not db.is_file() or db.resolve() != db:
        return
    scope = 'global'
    if cwd and Path(cwd).is_absolute() and Path(cwd).is_dir():
        root = Path(cwd).resolve()
        scope = resolve_project(root, vault, root, require_confirmed_marker=True).scope or 'global'

    def baseline(frame):
        lines = []
        for block in frame['blocks'][:5]:
            path = block['id'].removeprefix('memory:')
            gist = ' '.join(block['text'].split())
            if gist and path.isprintable() and len(path) <= 300:
                lines.append(f'- {path} — {gist[:320]}')
        emit('\n'.join(lines))

    # The existing retrieval service flushes its baseline before optional work.
    service = _service_factory(str(vault), baseline, shared_vault=str(vault))('retrieval')
    request = ContextRequest('lookup', 'oneshot', 1, 'recall', cwd or '', 'user', 0,
                             boundary=cwd, scope=scope, query=query)
    result = service(request)
    if result.blocks:
        baseline(result.to_wire())
    if result.suffix:
        emit(result.suffix)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != '--vault' or not Path(argv[1]).is_absolute():
        return 2
    os.environ['HF_HUB_OFFLINE'] = '1'
    try:
        # 0.8.0's offline fallback removes shared download staging files.
        from importlib.metadata import version
        if version('fastembed') == '0.8.0':
            return 0
        payload = json.loads(sys.stdin.buffer.read(32768))
        lookup(Path(argv[1]).resolve(strict=True), payload['query'], payload['cwd'],
               lambda text: print(json.dumps(text), flush=True))
    except (OSError, ValueError, TypeError, KeyError, ImportError):
        return 1
    return 0

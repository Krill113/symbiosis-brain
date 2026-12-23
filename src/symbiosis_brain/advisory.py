"""Opt-in second opinion. No ML imports, changes to search hits or remote fallback."""
from __future__ import annotations

import atexit
import json
import os
import queue
import re
import subprocess
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from . import retrieval_log

_SCRIPT = Path(__file__).with_name('_laya_worker.py')
_TIMEOUT = 1.0
_STARTUP_TIMEOUT = 60.0
_lock = threading.Lock()
_worker: _Worker | None = None


class _Worker:
    """One single-flight pipe. Discard the whole pipe on timeout, never a later answer."""

    def __init__(self, config: tuple[str, str]):
        self.config = config
        self.ready = threading.Event()
        self.requests = queue.Queue()
        self.started = time.monotonic()
        self.process = subprocess.Popen(
            [config[0], '-I', '-B', '-u', '-X', 'utf8', str(_SCRIPT), config[1]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                     HF_HUB_DISABLE_TELEMETRY='1', TOKENIZERS_PARALLELISM='false'),
        )
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        # Both writing a full pipe and reading a partial line can block. Neither runs
        # on the request thread; cold requests never queue private data for later.
        proc = self.process
        pending = None
        try:
            with proc.stdin, proc.stdout:
                self.model_id = proc.stdout.readline(128).decode('ascii').strip()
                if not re.fullmatch('[a-f0-9]{64}', self.model_id):
                    return
                self.ready.set()
                while (request := self.requests.get()) is not None:
                    payload, pending = request
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                    pending.set_result(json.loads(proc.stdout.readline(1024)))
                    pending = None
        except (OSError, ValueError):
            if pending is not None:
                pending.set_result(None)
        finally:
            self.ready.clear()
            if proc.poll() is None:
                proc.kill()
            proc.wait()

    def stop(self):
        self.ready.clear()
        self.requests.put(None)
        if self.process.poll() is None:
            self.process.kill()


def close():
    global _worker
    with _lock:
        if _worker is not None:
            _worker.stop()
            _worker = None


atexit.register(close)


def _passage(hit: dict) -> str:
    title = (hit.get('title') or '').strip()
    gist = (hit.get('gist') or '').strip()
    if not gist:
        return title[:390]
    return (gist if title.casefold() in gist.casefold() else f'{title} — {gist}')[:390]


def _fuse(scores: list[float]) -> int:
    # Both rankings are 1-based. Stable sort and max preserve original ties.
    ranks = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    return 1 + max(range(len(scores)), key=lambda i: 1 / (6 + i) + 1 / (6 + ranks.index(i)))


def advise(query: str, hits: list[dict], *, db_path: Path, event_id: int | None) -> int | None:
    """Return a position in the original top five, or None on opt-out, cold start or failure."""
    global _worker
    config = (os.getenv('SYMBIOSIS_BRAIN_LAYA_PYTHON', ''),
              os.getenv('SYMBIOSIS_BRAIN_LAYA_CHECKPOINT', ''))
    if not all(config) and _worker is None:
        return None
    if not _lock.acquire(blocking=False):
        return None
    try:
        if _worker is not None and _worker.config != config:
            _worker.stop()
            _worker = None
        if not all(config) or len(hits) < 2 or not query.strip() or len(query) > 4096:
            return None
        if _worker is None:
            python, checkpoint = map(Path, config)
            if not (python.is_absolute() and checkpoint.is_absolute()
                    and python.is_file() and checkpoint.is_dir()):
                return None
            _worker = _Worker(config)
            return None
        if not _worker.ready.is_set():
            if time.monotonic() - _worker.started > _STARTUP_TIMEOUT and _worker.process.poll() is None:
                _worker.stop()
            return None
        started = time.monotonic()
        passages = [_passage(hit) for hit in hits[:5]]
        if not all(passages):
            return None
        reply = Future()
        payload = json.dumps(dict(query=query, passages=passages)).encode('ascii') + b'\n'
        _worker.requests.put((payload, reply))
        scores = reply.result(timeout=_TIMEOUT)
        if scores is None:  # Too many tokens: do not rank incomplete evidence.
            return None
        if not isinstance(scores, list) or len(scores) != len(passages) or not all(
            type(x) in (float, int) and 0 <= x <= 1 for x in scores
        ):
            _worker.stop()
            return None
        position = _fuse(scores)
        if event_id is not None:
            retrieval_log.record_advice(db_path, event_id, model_id=_worker.model_id,
                                        scores=scores, position=position,
                                        elapsed_ms=round((time.monotonic() - started) * 1000))
        return position
    except Exception:
        if _worker is not None:
            _worker.stop()
        return None
    finally:
        _lock.release()

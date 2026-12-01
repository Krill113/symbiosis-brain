"""Exercise the actual parent/shell sinks with synthetic notes and vectors."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from symbiosis_brain.storage import Storage
from symbiosis_brain.sync import VaultSync


def test_supervisor_publishes_shared_hint_without_changing_local_bytes(tmp_path):
    root = Path(__file__).resolve().parents[2]
    vault, project, state = (tmp_path / x for x in ('vault', 'project', 'state'))
    for path in (vault, project, state):
        path.mkdir()
    (project/'CLAUDE.md').write_text('<!-- symbiosis-brain v1: scope=toy -->\n', encoding='utf-8')
    for scope, gist, text in (
        ('toy', 'Local packing policy.', 'The packing desk keeps its ledger open.'),
        ('other', 'Source gist.', 'Inspect tray.rotor and verify numbered inserts before starting a packing run.'),
    ):
        p = vault / scope / 'wiki/rotor.md'
        p.parent.mkdir(parents=True)
        p.write_text(f'---\nscope: {scope}\ntype: wiki\ntitle: Toy rotor\ngist: {gist}\n---\n\n{text}\n', encoding='utf8')
    storage = Storage(vault/'.index/brain.db')
    VaultSync(vault, storage).sync_all()
    storage._conn.close()
    # Deterministically exercise the existing lexical-only path, without fetching an embedding model.
    code = '''import sys
sys.path.insert(0,sys.argv.pop(1))
from symbiosis_brain.adapters.codex import supervisor
# Test-only trace for the Windows runner; stdout remains the hook protocol.
import time
started = time.monotonic()
def trace(stage):
    print(f'{time.monotonic()-started:.3f}s {stage}', file=sys.stderr, flush=True)
start_worker = supervisor._start_worker_before
def traced_start(*args):
    result = start_worker(*args)
    trace(f'worker acquired: {result[0] is not None}')
    return result
supervisor._start_worker_before = traced_start
popen = supervisor.subprocess.Popen
def traced_popen(*args, **kwargs):
    kwargs['stderr'] = sys.stderr
    return popen(*args, **kwargs)
supervisor.subprocess.Popen = traced_popen
communicate = supervisor._communicate_prompt
def traced_communicate(process, raw, deadline):
    result = communicate(process, raw, deadline)
    trace(f'worker response: {list(result[0] or {})}; exit status: {process.poll()}')
    return result
supervisor._communicate_prompt = traced_communicate
worker = supervisor._worker_command
trace_worker = """
import faulthandler
import time
worker_started = time.monotonic()
faulthandler.dump_traceback_later(5, repeat=True)
from symbiosis_brain.search import SearchEngine
SearchEngine._try_load_vec = lambda self: False
from symbiosis_brain.adapters.codex import adapter
print('worker imported', file=sys.stderr, flush=True)
for name in ('_resolve', '_state_update', '_routing_inputs', 'open_recall_runtime', 'prompt_recall', '_safe_emit'):
    def wrap(fn, name):
        def traced(*args, **kwargs):
            print('begin', name, file=sys.stderr, flush=True)
            result = fn(*args, **kwargs)
            print('end', name, file=sys.stderr, flush=True)
            return result
        return traced
    setattr(adapter, name, wrap(getattr(adapter, name), name))
"""
def lexical(deadline):
    cmd=worker(deadline)
    marker='from symbiosis_brain.adapters.codex.supervisor'
    cmd[4]=cmd[4].replace(marker, f'exec({trace_worker!r});{marker}')
    return cmd
supervisor._worker_command=lexical
raise SystemExit(supervisor.run_cli(sys.argv[1:]))
'''
    command = [sys.executable, '-I', '-B', '-c', code, str(root/'src'), '--vault', str(vault), '--event', 'UserPromptSubmit']
    env = {k: os.environ[k] for k in ('SYSTEMROOT','WINDIR','PATH') if k in os.environ}
    env.update({k: str(state) for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR','CODEX_HOME')})
    env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT=str(vault))
    request = dict(hook_event_name='UserPromptSubmit', cwd=str(project),
                   prompt='Inspect tray.rotor and verify numbered inserts.', session_id='toy-session')
    # Distinct state for each run keeps normal first-turn discipline and dedup identical.
    def run(flag, source=None):
        case=state/(flag+(source or ''));case.mkdir()
        owned=env | {k: str(case) for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR','CODEX_HOME')}
        payload=request if source is None else request | {'source': source}
        started = time.monotonic()
        reply=subprocess.run(command, input=json.dumps(payload).encode(), env=owned | {'SYMBIOSIS_BRAIN_CROSS_PROJECT':flag}, cwd=project, capture_output=True, timeout=17, check=True)
        response = json.loads(reply.stdout)
        assert 'hookSpecificOutput' in response, (
            f'flag={flag} source={source} elapsed={time.monotonic()-started:.3f}s '
            f'response={response} trace={reply.stderr.decode(errors="replace")}'
        )
        return response['hookSpecificOutput']['additionalContext']
    off=run('0')
    assert 'Local packing policy.' in off
    on=run('1')
    assert on.startswith(off+'\n\n[external memory')
    assert 'other/wiki/rotor.md' in on
    assert run('1','system') == off

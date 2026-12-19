"""Exercise the actual parent/shell sinks with synthetic notes and vectors."""
import json
import os
from pathlib import Path
import subprocess
import sys

from symbiosis_brain.adapters.codex.session_state import state_path
from symbiosis_brain.storage import Storage
from symbiosis_brain.sync import VaultSync


def test_supervisor_publishes_shared_hint_without_changing_local_bytes(tmp_path, monkeypatch):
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
worker = supervisor._worker_command
def lexical(deadline):
    cmd=worker(deadline)
    cmd[4]=cmd[4].replace('from symbiosis_brain.adapters.codex.supervisor', 'from symbiosis_brain.search import SearchEngine;SearchEngine._try_load_vec=lambda self:False;from symbiosis_brain.adapters.codex.supervisor')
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
        if os.name == 'nt':
            # Provision real private directories outside the timed hook. Each
            # case still starts with no per-session state or recall history.
            with monkeypatch.context() as setup:
                setup.setenv('CODEX_HOME', str(case))
                state_path(request['session_id'])
        owned=env | {k: str(case) for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR','CODEX_HOME')}
        payload=request if source is None else request | {'source': source}
        if flag in ('0', '1'):
            owned['SYMBIOSIS_BRAIN_CROSS_PROJECT'] = flag
        reply=subprocess.run(command, input=json.dumps(payload).encode(), env=owned, cwd=project, capture_output=True, timeout=17, check=True)
        return json.loads(reply.stdout)['hookSpecificOutput']['additionalContext']
    off=run('0')
    assert 'Local packing policy.' in off
    on=run('1')
    assert on.startswith(off+'\n\n[external memory')
    assert 'other/wiki/rotor.md' in on
    system = run('1', 'system')
    assert 'Local packing policy.' in system and '[external memory' not in system
    assert 'Memory: brain_search' not in system and 'Before broad code search' not in system
    env.pop('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT')
    assert run('default') == on
    env['SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT'] = str(state)
    assert run('wrong-pin') == off
    env.pop('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT')
    env['SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_SCOPES'] = 'other'
    assert run('excluded') == off
    env.pop('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_SCOPES')
    (project/'CLAUDE.md').write_text('<!-- symbiosis-brain v1: scope=toy, status=draft -->\n', encoding='utf-8')
    assert run('draft') == off

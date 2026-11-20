"""Freshness is shared by the context bridge and its consumers."""
import json
import os
from pathlib import Path
import subprocess

import pytest
from tests._bash_resolver import _find_bash
from tests.test_server_append_patch import initialized_server  # noqa: F401

HOOKS = Path(__file__).resolve().parents[1] / 'hooks'
BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason='Bash is required')


def _env(tmp_path):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('SB_', 'SYMBIOSIS_', 'CLAUDE_', 'ANTHROPIC_'))}
    env.update({'HOME': str(tmp_path), 'USERPROFILE': str(tmp_path),
                'TMPDIR': tmp_path.as_posix(), 'TMP': str(tmp_path),
                'TEMP': str(tmp_path), 'BASH_ENV': '', 'ENV': '', 'SB_NOW': '1000'})
    return env


@pytest.mark.parametrize('record,legacy,expected', [
    ('45\t1000\n', '45\n', '45'), ('0\t1000\n', '0\n', '0'),
    ('45\t940\n', '45\n', '45'), ('45\t939\n', '45\n', ''),
    ('45\t1001\n', '45\n', ''), ('45\tbad\n', '45\n', ''),
    ('45\t1000', '45\n', ''), ('45\t1000\n', '44\n', ''),
    ('unknown\t1000\n', '45\n', ''), ('101\t1000\n', '101\n', ''),
])
def test_observation_reader(tmp_path, record, legacy, expected):
    (tmp_path / 'brain-context-state-fixture').write_text(record, encoding='utf-8', newline='')
    (tmp_path / 'brain-context-pct-fixture').write_text(legacy, encoding='utf-8', newline='')
    result = subprocess.run(
        [BASH, '-c', '. "$1"; sb_context_read fixture; printf "%s" "$SB_CONTEXT_PCT"',
         '_', (HOOKS / 'sb-hooklib.sh').as_posix()],
        cwd=tmp_path, env=_env(tmp_path), capture_output=True,
        text=True, encoding='utf-8', timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr, result.stderr
    assert result.stdout == expected


@pytest.mark.parametrize('state,expected', [('45\t1000\n', '45'), ('45\t1\n', None), ('unknown\t1000\n', None)])
def test_save_marker_only_uses_fresh_observation(tmp_path, state, expected):
    (tmp_path / 'brain-context-pct-fixture').write_text('45\n', encoding='utf-8', newline='')
    (tmp_path / 'brain-context-state-fixture').write_text(state, encoding='utf-8', newline='')
    result = subprocess.run([BASH, (HOOKS / 'brain-save-marker.sh').as_posix()],
                            input='{"session_id":"fixture","tool_response":{"text":"Saved"}}',
                            env=_env(tmp_path), cwd=tmp_path, capture_output=True,
                            text=True, encoding='utf-8', timeout=10)
    assert result.returncode == 0
    marker = tmp_path / 'brain-last-save-pct-fixture'
    assert (marker.read_text(encoding='utf-8').strip() if marker.exists() else None) == expected


@pytest.mark.parametrize('state', ['45\t1\n', 'unknown\t1000\n'])
def test_stop_does_not_trigger_on_unavailable_observation(tmp_path, state):
    (tmp_path / 'brain-context-pct-fixture').write_text('45\n', encoding='utf-8', newline='')
    (tmp_path / 'brain-context-state-fixture').write_text(state, encoding='utf-8', newline='')
    result = subprocess.run([BASH, (HOOKS / 'brain-save-trigger.sh').as_posix(), 'stop'],
                            input='{"session_id":"fixture"}', env=_env(tmp_path),
                            cwd=tmp_path, capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert result.returncode == 0
    assert not result.stdout and not result.stderr



@pytest.mark.parametrize('case', ['reject', 'partial', 'section', 'eof'])
async def test_guarded_save_response_recognition(initialized_server, tmp_path, monkeypatch, case):
    from mcp import types
    from symbiosis_brain.adapters.codex.adapter import _is_successful_save

    server = initialized_server
    monkeypatch.setattr(server._search, 'index_note', lambda *_: None)
    path = 'wiki/save.md'
    args = dict(path=path, title='Sample', body='## Updates\nOriginal', gist='Sample example')
    assert (await server.call_tool('brain_write', args))[0].text.startswith('Saved:')
    tool = 'brain_append'
    if case == 'reject':
        tool = 'brain_write'
    else:
        args = dict(path=path, content='New', **({'target': 'eof'} if case == 'eof' else {'section': 'Updates'}))
    if case == 'partial':
        def fail(*_):
            raise OSError('synthetic vector failure')
        monkeypatch.setattr(server._search, 'index_note', fail)
    req = types.CallToolRequest(method='tools/call', params=types.CallToolRequestParams(name=tool, arguments=args))
    reply = (await server.app.request_handlers[types.CallToolRequest](req)).model_dump(mode='json', by_alias=True)
    positive = case in ('section', 'eof')
    prefix = {'reject': 'Error: WRITE_CREATE_CONFLICT', 'partial': 'Error: WRITE_COMMITTED_REPAIR_NEEDED',
              'section': "Appended to 'Updates'", 'eof': 'Appended to EOF'}[case]
    assert reply['content'][0]['text'].startswith(prefix)
    payload = dict(session_id='fixture', tool_name='mcp__symbiosis-brain__' + tool, tool_response=reply)
    assert _is_successful_save(payload) == positive
    hook_tmp = tmp_path / 'hook'
    hook_tmp.mkdir()
    (hook_tmp / 'brain-context-state-fixture').write_bytes(b'45\t1000\n')
    (hook_tmp / "brain-context-pct-fixture").write_bytes(b"45" + bytes([10]))
    marker = hook_tmp / 'brain-last-save-pct-fixture'
    marker.write_bytes(b'12\n')
    result = subprocess.run([BASH, (HOOKS / 'brain-save-marker.sh').as_posix()],
                            input=json.dumps(payload), env=_env(hook_tmp), cwd=hook_tmp,
                            capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert result.returncode == 0, result.stderr
    assert marker.read_text(encoding='utf-8').strip() == ('45' if positive else '12')

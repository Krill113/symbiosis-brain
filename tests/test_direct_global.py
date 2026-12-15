import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from symbiosis_brain.cross_project import Capture, hints
from symbiosis_brain.storage import Storage
from symbiosis_brain.sync import VaultSync

ROOT=Path(__file__).resolve().parents[1]
QUERY='How does aqua.reader rotate the bearing during calibration on version 2.0?'
BODY='The aqua.reader rotates the bearing during calibration on version 2.0. Start with a stationary gear.'


def note(vault,path,scope,body,extra=''):
    f=vault/path
    f.parent.mkdir(parents=True,exist_ok=True)
    f.write_text(f'---\nscope: {scope}\ntype: pattern\ntitle: Reader log\n{extra}---\n\n{body}\n',encoding='utf-8')
    return f


@pytest.mark.parametrize('hook', ['prompt-check', 'pre-action'])
@pytest.mark.parametrize('cwd_scope', ['marked', 'unknown', 'stale', 'nested', 'large'])
def test_automatic_hooks_never_search_unrelated_scopes(tmp_path, hook, cwd_scope):
    bash = os.environ.get('PROBE_BASH')
    if not bash:
        pytest.skip('set PROBE_BASH to installed Bash')
    project = tmp_path / 'project'
    project.mkdir()
    if cwd_scope in {'marked', 'large'}:
        (project / 'CLAUDE.md').write_text('<!-- symbiosis-brain v1: scope=quartz -->', encoding='utf-8')
    vault = tmp_path / 'vault'
    note(vault, 'quartz/patterns/local.md', 'quartz', BODY, 'gist: LOCAL_SENTINEL\n')
    note(vault, 'global/patterns/common.md', 'global', BODY, 'gist: GLOBAL_SENTINEL\n')
    note(vault, 'raven/patterns/foreign.md', 'raven', BODY, 'gist: FOREIGN_SENTINEL\n')
    (tmp_path / 'sitecustomize.py').write_text(
        'from symbiosis_brain.search import SearchEngine\n'
        'SearchEngine._try_load_vec = lambda *a, **kw: False\n', encoding='utf-8',
    )
    env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'WINDIR') if k in os.environ}
    env.update({k: str(tmp_path) for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMPDIR', 'TMP', 'TEMP')})
    env.update(PYTHONPATH=os.pathsep.join((str(tmp_path), str(ROOT / 'src'))),
               PYTHONDONTWRITEBYTECODE='1', SYMBIOSIS_BRAIN_CROSS_PROJECT='0',
               SYMBIOSIS_BRAIN_VAULT=str(vault), SYMBIOSIS_BRAIN_PYTHON=sys.executable,
               SYMBIOSIS_BRAIN_TOOLS=str(ROOT))
    if cwd_scope == 'stale':
        env['SYMBIOSIS_BRAIN_SCOPE'] = 'raven'
        (tmp_path / 'brain-scope-toy').write_text('raven\n', encoding='utf-8')
    payload = dict(session_id='toy', cwd=str(project))
    if hook == 'prompt-check':
        cmd = [bash, str(ROOT / 'hooks/brain-save-trigger.sh'), hook]
        payload.update(prompt=QUERY)
    else:
        cmd = [bash, str(ROOT / 'hooks/brain-pre-action-trigger.sh')]
        payload.update(tool_name='Task', tool_input={'prompt': QUERY})
    if cwd_scope == 'nested':
        foreign = tmp_path / 'foreign'
        foreign.mkdir()
        (foreign / 'CLAUDE.md').write_text('<!-- symbiosis-brain v1: scope=raven -->', encoding='utf-8')
        payload = {'tool_input': {**payload.pop('tool_input', {}), 'cwd': foreign.as_posix()}, **payload}
    if cwd_scope == 'large':
        payload = {'padding': 'x' * 120_000, **payload}
    result = subprocess.run(cmd, input=json.dumps(payload).encode(), cwd=project,
                            env=env, capture_output=True, check=True, timeout=30)
    assert b'global/patterns/common.md' in result.stdout, result.stderr
    assert (b'quartz/patterns/local.md' in result.stdout) == (cwd_scope in {'marked', 'large'})
    assert b'raven/patterns/foreign.md' not in result.stdout
    assert b'FOREIGN_SENTINEL' not in result.stdout


def test_actual_ordinary_prompt_hook(tmp_path):
    bash=os.environ.get('PROBE_BASH')
    if not bash:
        pytest.skip('set PROBE_BASH to installed Bash')
    top=tmp_path.resolve(); project=top/'project'; project.mkdir()
    (project/'CLAUDE.md').write_text('<!-- symbiosis-brain v1: scope=quartz -->', encoding='utf-8')
    vault=top/'vault'
    note(vault,'quartz/patterns/local.md','quartz','Xylophone mallet velvet metronome')
    note(vault,'quartz/patterns/primary.md','quartz',BODY)
    note(vault,'global/patterns/common.md','global',BODY)
    note(vault,'wren/patterns/backup.md','wren',BODY)
    source=note(vault,'raven/patterns/bearing.md','raven',BODY)
    # Use the actual CLI and FTS, force vector inference off for this offline fixture.
    # Optional failure simulates an unusable connection; baseline code stays real.
    (top/'sitecustomize.py').write_text('''import os, pathlib
from symbiosis_brain import search
assert pathlib.Path(search.__file__).resolve().is_relative_to(pathlib.Path(os.environ['TEST_SRC']))
search.SearchEngine._try_load_vec=lambda *a,**kw: False
from symbiosis_brain import cross_project
if os.environ.get('TEST_MODE')=='fault':
    def fail(*a,**kw): os._exit(139)
    cross_project.hints=fail
if os.environ.get('TEST_MODE','').startswith('stale'):
    before=cross_project.hints
    def stale(*args, **kwargs):
        (args[0]/'raven/patterns/bearing.md').write_text('changed after baseline sync')
        return before(*args, **kwargs)
    cross_project.hints=stale
''',encoding='utf-8')
    def run(mode,query=QUERY):
        scratch=top/(mode+str(len(query))); scratch.mkdir()
        t=str(scratch)
        env={k:os.environ[k] for k in ('PATH','SYSTEMROOT','WINDIR') if k in os.environ}
        env.update({k:t for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TMPDIR','TMP','TEMP')})
        env.update(TEST_SRC=str(ROOT/'src'),PYTHONPATH=os.pathsep.join((str(top),str(ROOT/'src'))),TEST_MODE=mode,
                   SYMBIOSIS_BRAIN_VAULT=str(vault),SYMBIOSIS_BRAIN_PYTHON=sys.executable,
                   SYMBIOSIS_BRAIN_RULES_TEXT='Synthetic rule',SYMBIOSIS_BRAIN_RULES_TURN_INTERVAL='1',PYTHONDONTWRITEBYTECODE='1')
        profile = scratch/('profile' if mode == 'custom-profile' else '.claude')
        if mode in ('custom-profile', 'named-default'):
            env['CLAUDE_CONFIG_DIR'] = str(profile)
        hooks = profile/'hooks'
        hooks.mkdir(parents=True)
        hook = hooks/'brain-save-trigger.sh'
        for name in ('brain-save-trigger.sh', 'sb-hooklib.sh'):
            (hooks/name).write_bytes((ROOT/'hooks'/name).read_bytes())
        if mode not in {'unbound', 'explicit-unbound'}:
            (profile/'settings.json').write_text(json.dumps({
                'env': {'SYMBIOSIS_BRAIN_VAULT': str(top if mode == 'redirect' else vault)},
                'hooks': {'UserPromptSubmit': [{'hooks': [{'type': 'command',
                    'command': f'bash {hook.as_posix()} prompt-check' if mode == 'custom-profile'
                    else 'bash ~/.claude/hooks/brain-save-trigger.sh prompt-check'}]}]},
            }), encoding='utf-8')
        overlay = project/'.claude'/'settings.local.json'
        if mode.startswith('overlay'):
            overlay.parent.mkdir(exist_ok=True)
            key, value = {
                'overlay-pin': ('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT', str(vault)),
                'overlay-off': ('SYMBIOSIS_BRAIN_CROSS_PROJECT', '1'),
                'overlay-exclusion': ('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_FOLDERS', ''),
            }[mode]
            overlay.write_text(json.dumps({'env': {key: value}}), encoding='utf-8')
            env[key] = value
        if mode == 'mismatch':
            env['SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT']=str(top)
        elif mode.startswith(('on', 'filtered', 'stale', 'explicit', 'overlay')) or mode == 'fault':
            env['SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT']=str(vault)
        if mode.startswith('off'):
            env['SYMBIOSIS_BRAIN_CROSS_PROJECT']='0'
        if mode.startswith('filtered'):
            env['SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_FOLDERS']='raven/patterns'
        try:
            r=subprocess.run([bash,str(hook),'prompt-check'],input=json.dumps(dict(session_id='toy',cwd=project.as_posix(),prompt=query)).encode(),
                             cwd=project,env=env,capture_output=True,check=True,timeout=30)
        finally:
            if mode.startswith('overlay'):
                overlay.unlink()
        return r.stdout
    off=run('off')
    assert b'[memory:' in off and b'Synthetic rule' in off
    # Optional recall can legitimately miss on slow Windows I/O. Each attempt
    # must be either a complete hint or an exact baseline; require one real hit.
    on=off
    for attempt in range(3):
        on=run(f'on{attempt}')
        if on!=off:
            break
    assert on.startswith(off.removesuffix(b'</system-reminder>\n')+b'\n[external memory')
    assert b'raven/patterns/bearing.md' in on
    assert on.count(b'[external memory') == 1
    assert len(on.split(b'[external memory',1)[1].splitlines()) == 4
    assert b'If a hint would change' not in on
    assert run('fault')==off
    assert run('mismatch') == off
    assert run('redirect') == off
    assert run('unbound') == off
    for mode in ('overlay-pin', 'overlay-off', 'overlay-exclusion'):
        assert run(mode) == off
    assert run('explicit-unbound') == on
    assert run('custom-profile') == on
    for attempt in range(3):
        default = run(f'default{attempt}')
        if default != off:
            break
    assert default == on
    assert run('named-default') == on
    for attempt in range(3):
        filtered = run(f'filtered{attempt}')
        if filtered != off:
            break
    assert b'wren/patterns/backup.md' in filtered
    assert b'raven/patterns/bearing.md' not in filtered
    for key,q in [('nomatch','Xylophone mallet velvet metronome'),('service', '<cross-session-message> '+QUERY)]:
        assert run(key,q)==run('off_'+key,q)
    for attempt in range(3):
        assert b'raven/patterns/bearing.md' not in run(f'stale{attempt}')
        if source.read_text(encoding='utf-8') == 'changed after baseline sync':
            break
    assert source.read_text(encoding='utf-8')=='changed after baseline sync'

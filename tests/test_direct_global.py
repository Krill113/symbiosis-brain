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
if os.environ.get('TEST_MODE')=='stale':
    before=cross_project.hints
    def stale(*args):
        (args[0]/'raven/patterns/bearing.md').write_text('changed after baseline sync')
        return before(*args)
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
        if mode != 'unknown':
            env['SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT']=str(vault)
        if mode.startswith('off'):
            env['SYMBIOSIS_BRAIN_CROSS_PROJECT']='0'
        r=subprocess.run([bash,str(ROOT/'hooks/brain-save-trigger.sh'),'prompt-check'],input=json.dumps(dict(session_id='toy',cwd=project.as_posix(),prompt=query)).encode(),
                         cwd=project,env=env,capture_output=True,check=True,timeout=12)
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
    assert run('unknown')==off
    for key,q in [('nomatch','Xylophone mallet velvet metronome'),('service', '<cross-session-message> '+QUERY)]:
        assert run(key,q)==run('off_'+key,q)
    assert b'raven/patterns/bearing.md' not in run('stale')
    assert source.read_text(encoding='utf-8')=='changed after baseline sync'

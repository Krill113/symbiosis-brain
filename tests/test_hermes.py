"""Hermes is not a Brain runtime dependency. Exercise its boundary on synthetic data."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


QUERY = 'Inspect the amber rotor before packing.'


def test_hermes_resource_is_a_manual_plugin():
    from symbiosis_brain.install_cli import build_parser
    parser = build_parser()
    args = parser.parse_args(['resources', '--hermes'])
    from contextlib import redirect_stdout
    from io import StringIO
    output = StringIO()
    with redirect_stdout(output):
        assert args.func(args) == 0
    path = Path(output.getvalue().strip())
    assert path.is_absolute() and (path / 'plugin.yaml').is_file()
    assert (path / '__init__.py').is_file()
    with pytest.raises(SystemExit):
        parser.parse_args(['resources', '--hermes', '--skills'])


def test_lookup_does_not_create_index(tmp_path):
    result = subprocess.run([sys.executable, '-I', '-c',
        'from symbiosis_brain.entry_cli import main; raise SystemExit(main())',
        'hermes-recall', '--vault', str(tmp_path)],
        input=json.dumps({'query': QUERY, 'cwd': None}), encoding='utf-8', capture_output=True, timeout=10)
    assert result.returncode == 0 and not result.stdout.strip()
    assert not list(tmp_path.iterdir())


def test_hermes_skips_unsafe_offline_backend(monkeypatch, tmp_path):
    from importlib import metadata
    from symbiosis_brain.adapters.hermes import recall

    monkeypatch.setattr(metadata, 'version', lambda name: '0.8.0')
    monkeypatch.setattr(recall, 'lookup', lambda *args: pytest.fail('must not initialize FastEmbed 0.8.0'))
    from io import BytesIO, TextIOWrapper
    monkeypatch.setattr(sys, 'stdin', TextIOWrapper(BytesIO(json.dumps({'query': QUERY, 'cwd': None}).encode())))
    assert recall.main(['--vault', str(tmp_path)]) == 0


@pytest.mark.parametrize('case', ['dm', 'unknown', 'parent', 'draft', 'project', 'off', 'excluded', 'failure'])
def test_hermes_scoped_frames(tmp_path, monkeypatch, case):
    from tests.opencode.test_readonly_index import _fixture, _add_candidates
    from symbiosis_brain import search, cross_project
    from symbiosis_brain.adapters.hermes.recall import lookup
    from hashlib import sha256
    import sqlite3

    vault = tmp_path / 'vault'
    db = vault / '.index/brain.db'
    db.parent.mkdir(parents=True)
    _fixture(db)
    _add_candidates(db)
    note = vault / 'other/wiki/rotor.md'
    note.parent.mkdir(parents=True)
    text = '---\nscope: other\ntype: wiki\n---\n' + QUERY
    note.write_text(text, encoding='utf-8')
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO notes VALUES (?, ?, ?, 'wiki', 'other', '[]', ?, ?, 'now', 'now', NULL, NULL)",
                     ('other/wiki/rotor.md', 'Amber rotor', text, '{"gist":"Check rotation"}', sha256(text.encode()).hexdigest()[:16]))
        conn.execute("INSERT INTO notes_fts(rowid,title,content,tags) SELECT rowid,title,content,tags FROM notes WHERE scope='other'")
    monkeypatch.setattr(search, '_embed_query', lambda query, model: [1., 0., 0., 0.])
    monkeypatch.delenv('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT', raising=False)
    monkeypatch.setenv('SYMBIOSIS_BRAIN_CROSS_PROJECT', '0' if case == 'off' else '1')
    monkeypatch.setenv('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_SCOPES', 'other' if case == 'excluded' else '')
    if case == 'failure':
        def fail(*args, **kwargs):
            raise OSError('optional unavailable')
        monkeypatch.setattr(cross_project, 'hints', fail)
    cwd = tmp_path / 'sample'
    cwd.mkdir()
    if case != 'unknown':
        marker = 'scope=sample, status=draft' if case == 'draft' else 'scope=sample'
        (cwd / 'CLAUDE.md').write_text(f'<!-- symbiosis-brain v1: {marker} -->', encoding='utf-8')
    if case == 'parent':
        cwd = cwd / 'child'
        cwd.mkdir()
    frames = []
    lookup(vault, QUERY, None if case == 'dm' else str(cwd), frames.append)
    assert 'global/amber.md' in frames[0]
    assert ('sample/decisions/amber.md' in frames[0]) == (case in {'project', 'off', 'excluded', 'failure'})
    assert 'other/' not in frames[0]
    assert ('other/wiki/rotor.md' in ''.join(frames[1:])) == (case == 'project')

"""Direct public top-five recall: captured vector, grant, and no refill."""
import struct
import time

from symbiosis_brain.cross_project import Capture, hints
from symbiosis_brain.search import SearchEngine
from symbiosis_brain.storage import Storage
from symbiosis_brain.sync import VaultSync


def test_public_order_filters_after_limit_and_reuses_vector(tmp_path, monkeypatch):
    vault = tmp_path.resolve()
    model = 'intfloat/multilingual-e5-small-int8'
    def vector(x):
        return struct.pack('<384f', x, *([0.] * 383))
    paths = ['quartz/patterns/local.md', 'global/patterns/common.md',
             'raven/patterns/expired.md', 'wren/patterns/first.md',
             'raven/patterns/second.md', 'raven/patterns/sixth.md']
    for i, path in enumerate(paths):
        f = vault / path
        f.parent.mkdir(parents=True, exist_ok=True)
        date = 'valid_to: 2000-01-01\n' if i == 2 else ''
        f.write_text(f'---\nscope: {path.split("/")[0]}\ntype: pattern\ntitle: Sample {i}\ngist: Evidence {i}\n{date}---\n\nExample.\n', encoding='utf8')
    storage = Storage(vault / '.index/brain.db')
    try:
        storage.set_schema_version('embedding_model', model)
        VaultSync(vault, storage).sync_all()
        assert SearchEngine(storage)._vec_enabled
        storage._conn.executemany('INSERT INTO notes_vec(path,embedding) VALUES (?,?)',
                                  [(p, vector(i + 1.)) for i, p in enumerate(paths)])
        storage._conn.commit()
        def run(active=model, visible='', budget=2):
            return hints(vault, 'quartz', 'unmatchedxyz', Capture([(vector(1.), active)], True),
                         visible, (), time.monotonic() + budget)
        monkeypatch.setenv('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT', str(vault.parent))
        assert run() == ''
        monkeypatch.setenv('SYMBIOSIS_BRAIN_PUBLIC_RECALL_VAULT', str(vault))
        result = run()
        assert result.splitlines()[1:] == [f'- {paths[i]} — Evidence {i}' for i in (3, 4)]
        assert run(visible=paths[3]).splitlines()[1:] == [f'- {paths[4]} — Evidence 4']
        assert not run(active='wrong-model') and not run(budget=-1)
        for raw, expected in [('wren\\patterns', [4]), ('wren/patterns/', [4]), ('wren/pattern', [3, 4]), ('../patterns', [])]:
            monkeypatch.setenv('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_FOLDERS', raw)
            result = run()
            assert result.splitlines()[1:] == [f'- {paths[i]} — Evidence {i}' for i in expected]
        import os
        from symbiosis_brain.cross_project import _exclusions
        monkeypatch.setenv('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_FOLDERS', 'wren/straße')
        assert not os.path.normcase('wren/strasse/note.md').startswith(_exclusions()[1])
        monkeypatch.delenv('SYMBIOSIS_BRAIN_CROSS_PROJECT_EXCLUDE_FOLDERS')
        (vault / paths[4]).write_text('stale after indexing', encoding='utf8')
        assert not run(visible=paths[3])  # never refill from row six
    finally:
        storage._conn.close()

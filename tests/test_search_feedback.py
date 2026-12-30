"""A rating must name a particular result, never the latest search in a process."""
import asyncio
import re

import pytest

from symbiosis_brain import retrieval_log, server
from symbiosis_brain.search import SearchEngine
from symbiosis_brain.storage import Storage
from symbiosis_brain.temporal import TemporalManager


@pytest.fixture
def journal(monkeypatch, db_path, tmp_vault):
    retrieval_log.close()
    monkeypatch.setattr(retrieval_log, '_env_enabled', True)
    monkeypatch.setattr(retrieval_log, '_disabled', False)
    monkeypatch.setenv('SYMBIOSIS_BRAIN_FEEDBACK', 'on')
    monkeypatch.delenv('SYMBIOSIS_BRAIN_LAYA_PYTHON', raising=False)
    storage = Storage(db_path)
    for key in ('apple', 'pear'):
        storage.upsert_note(path=f'wiki/{key}.md', title=key, scope='global', note_type='wiki',
                            content='orchard '+key, frontmatter={'gist': key+' gist'}, tags=[])
    engine = SearchEngine(storage)
    monkeypatch.setattr(engine, '_vec_enabled', False)
    for k, v in dict(_storage=storage, _search=engine, _ready=None, _vault_path=tmp_vault,
                     _temporal=TemporalManager(storage)).items():
        monkeypatch.setattr(server, k, v)
    try:
        yield storage._conn
    finally:
        retrieval_log.close()
        storage.close()


def call(tool, **kw):
    return asyncio.run(server.call_tool(tool, kw))[0].text


def refs(text):
    return re.findall(r'\[ref:([0-9a-f]{10})\]', text)


def test_exact_hit_survives_interleaved_search_and_repeat(journal):
    first = call('brain_search', query='orchard', mode='gist')
    assert len(refs(first)) == 2
    event = journal.execute('SELECT max(id) FROM retrieval_event').fetchone()[0]
    second = call('brain_search', query='orchard')
    for result in (first, second):
        assert 'Optional next call:' not in result and 'feedback=' not in result
    assert not set(refs(first)) & set(refs(second)) and len(refs(second)) == 2
    rating = 'used:'+refs(first)[1]
    for _ in range(2):
        assert 'orchard apple' in call('brain_read', path='wiki/apple.md', feedback=rating)
    call('brain_search', query='apple', feedback='stale:'+refs(second)[0])
    data = journal.execute('SELECT event_id, rank, outcome FROM retrieval_feedback ORDER BY event_id').fetchall()
    assert [tuple(x) for x in data] == [(event, 1, 'used'), (event+1, 0, 'stale')]
    journal.execute('DELETE FROM retrieval_event WHERE id=?', (event,))
    assert 'orchard apple' in call('brain_read', path='wiki/apple.md', feedback=rating)
    assert journal.execute('SELECT count(*) FROM retrieval_feedback').fetchone()[0] == 1


def test_delayed_feedback_from_another_process_and_rotation(journal, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv(retrieval_log.ENV_SWITCH, 'on')

    ref = refs(call('brain_search', query='orchard', mode='gist'))[1]
    event = journal.execute('SELECT max(id) FROM retrieval_event').fetchone()[0]
    call('brain_search', query='orchard')
    # The receiving process has never seen this hit in memory.
    subprocess.run([sys.executable, '-I', '-c',
                    'from pathlib import Path; import sys; from symbiosis_brain import feedback; '
                    'feedback.record(Path(sys.argv[1]), sys.argv[2])',
                    str(server._storage.db_path), 'used:'+ref], check=True)
    row = journal.execute('SELECT event_id, rank, outcome FROM retrieval_feedback').fetchone()
    assert tuple(row) == (event, 1, 'used')
    assert 'Feedback: recorded' in call('brain_status', feedback='stale:'+ref)
    assert journal.execute('SELECT outcome FROM retrieval_feedback').fetchone()[0] == 'stale'
    journal.execute("UPDATE retrieval_event SET ts='2000-01-01' WHERE id=?", (event,))
    journal.commit()
    assert retrieval_log.rotate(server._storage.db_path) == 1
    assert 'Feedback: not recorded' in call('brain_status', feedback='used:'+ref)
    assert not journal.execute('SELECT 1 FROM retrieval_feedback').fetchone()
    assert not journal.execute('SELECT 1 FROM retrieval_ref WHERE event_id=?', (event,)).fetchone()


def test_only_explicit_status_feedback_gets_a_receipt(journal):
    assert 'Feedback:' not in call('brain_status')
    assert 'Feedback: not recorded' in call('brain_status', feedback='used:bad')
    ref = refs(call('brain_search', query='apple'))[0]
    journal.execute('CREATE TABLE retrieval_feedback(unrelated INTEGER)')
    assert 'Feedback: not recorded' in call('brain_status', feedback='used:'+ref)


def test_invalid_reference_cannot_break_the_carrying_operation(journal):
    call('brain_search', query='apple')
    assert 'Feedback: not recorded' in call('brain_status', feedback='used:'+'\ud800'*10)


def test_reference_collision_never_retargets_or_publishes_a_partial_batch(journal, monkeypatch):
    from symbiosis_brain import feedback

    first = refs(call('brain_search', query='apple'))[0]
    other = '0'*10 if first != '0'*10 else '1'*10
    tokens = iter([other, first])
    monkeypatch.setattr(feedback.secrets, 'token_hex', lambda _: next(tokens))
    result = call('brain_search', query='orchard', mode='gist')
    assert 'apple gist' in result and 'pear gist' in result and not refs(result)
    assert journal.execute('SELECT count(*) FROM retrieval_ref').fetchone()[0] == 1
    assert 'Feedback: recorded' in call('brain_status', feedback='used:'+first)
    assert journal.execute('SELECT event_id FROM retrieval_feedback').fetchone()[0] == 1


def test_optional_and_never_implicit(journal, monkeypatch):
    tools = {t.name for t in asyncio.run(server.list_tools()) if 'feedback' in t.inputSchema['properties']}
    assert {'brain_search','brain_read','brain_write','brain_append','brain_patch','brain_status'} <= tools
    ref = refs(call('brain_search', query='apple'))[0]
    original = call('brain_read', path='wiki/apple.md')
    assert call('brain_read', path='wiki/apple.md', feedback='used:bad') == original
    assert call('brain_read', path='wiki/apple.md', feedback='wrong:0000000000') == original
    monkeypatch.delenv('SYMBIOSIS_BRAIN_FEEDBACK')
    assert call('brain_read', path='wiki/apple.md', feedback='wrong:'+ref) == original
    assert all('feedback' not in t.inputSchema['properties'] for t in asyncio.run(server.list_tools()))
    assert call('brain_search', query='apple', mode='gist') == '[memory: 1 hits, scope=all]\n- wiki/apple.md — apple gist'
    assert not journal.execute("SELECT 1 FROM sqlite_master WHERE name='retrieval_feedback'").fetchone()


def test_changed_assessment_replaces_the_hit_without_editing_a_note(journal):
    ref = refs(call('brain_search', query='apple'))[0]
    call('brain_read', path='wiki/pear.md', feedback='wrong:'+ref)
    call('brain_read', path='wiki/apple.md', feedback='used:'+ref)
    assert [row[0] for row in journal.execute('SELECT outcome FROM retrieval_feedback')] == ['used']
    assert all(ref not in row[0] for row in journal.execute('SELECT content FROM notes'))


def test_no_journal_no_feedback(journal, monkeypatch):
    monkeypatch.setattr(retrieval_log, '_env_enabled', False)
    assert not refs(call('brain_search', query='apple'))
    assert not journal.execute('SELECT 1 FROM retrieval_event').fetchone()


def test_optional_journal_failure_does_not_break_read(journal):
    ref = refs(call('brain_search', query='apple'))[0]
    journal.execute('CREATE TABLE retrieval_feedback(unrelated INTEGER)')
    assert 'orchard apple' in call('brain_read', path='wiki/apple.md', feedback='used:'+ref)


def test_advice_only_suggests_and_never_reorders(journal, monkeypatch):
    from symbiosis_brain import advisory
    monkeypatch.delenv('SYMBIOSIS_BRAIN_FEEDBACK')
    for mode in ('gist','preview'):
        original = call('brain_search', query='orchard', mode=mode)
        seen = []
        def advise(query, hits, *, db_path, event_id):
            seen.append((event_id, hits[1].get('gist')))
            return 2
        monkeypatch.setattr(advisory, 'advise', advise)
        text = call('brain_search', query='orchard', mode=mode)
        assert text.startswith(original+'\n') and 'Laya' in text and '#2' in text
        assert seen[0][0] and seen[0][1].endswith(' gist')
        def fail(*a, **kw):
            raise TimeoutError
        monkeypatch.setattr(advisory, 'advise', fail)
        assert call('brain_search', query='orchard', mode=mode) == original

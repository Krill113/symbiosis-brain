"""Synthetic end-to-end checks for the optional local second opinion."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from symbiosis_brain import retrieval_log as log
from symbiosis_brain.storage import Storage


@pytest.fixture
def journal(db_path, monkeypatch):
    log.close()
    monkeypatch.setattr(log, '_disabled', False)
    monkeypatch.setattr(log, '_env_enabled', True)
    monkeypatch.setattr(log, '_skipped_pending', 0)
    monkeypatch.delenv('SYMBIOSIS_BRAIN_LAYA_PYTHON', raising=False)
    monkeypatch.delenv('SYMBIOSIS_BRAIN_LAYA_CHECKPOINT', raising=False)
    Storage(db_path).close()
    with closing(sqlite3.connect(db_path, isolation_level=None)) as db:
        yield db_path, db
    log.close()


def hits():
    return [dict(path=f'private/{i}.md', title=f'Title {i}', gist='short', content='not a gist')
            for i in range(6)]


def search(path, receipt, source='mcp_search'):
    ctx = log.LogContext(source, path, receipt=receipt)
    log.record(ctx, query='private query', scope=None, mode='gist', fts_mode='any',
               hits=hits(), latency_ms=3, vec_enabled=True, model_id='model-a')


def test_receipt_only_after_visible_commit_and_only_for_mcp_search(journal, monkeypatch):
    path, db = journal
    visible = []

    class Receipt(list):
        def append(self, value):
            visible.append(db.execute('SELECT count(*) FROM retrieval_hit WHERE event_id=?',
                                      (value,)).fetchone()[0])
            super().append(value)

    receipt = Receipt()
    search(path, receipt, 'hook_prompt')
    search(path, receipt)
    assert visible == [6]
    assert db.execute('SELECT id, session_id FROM retrieval_event WHERE source="mcp_search"').fetchall() == [(receipt[0], None)]
    monkeypatch.setattr(log, '_env_enabled', False)
    search(path, receipt)
    assert len(receipt) == 1
    monkeypatch.setattr(log, '_env_enabled', True)
    db.execute("CREATE TRIGGER stop_hit BEFORE INSERT ON retrieval_hit BEGIN SELECT RAISE(ABORT, 'stop'); END")
    search(path, receipt)
    assert len(receipt) == 1
    assert db.execute('SELECT count(*) FROM retrieval_event').fetchone()[0] == 2


def test_search_records_actual_model_or_fts_only(journal, monkeypatch):
    from symbiosis_brain.search import SearchEngine
    path, db = journal
    storage = Storage(path)
    try:
        monkeypatch.setattr(SearchEngine, '_try_load_vec', lambda self: True)
        engine = SearchEngine(storage, model_name='configured-model')
        monkeypatch.setattr(engine, 'search_vector', lambda *args, **kw: [])
        ids = []
        for enabled in (True, False):
            engine._vec_enabled = enabled
            engine.search('unknown', log_ctx=log.LogContext('mcp_search', path, receipt=ids))
        assert len(ids) == 2
        assert db.execute('SELECT event_id, model_id FROM retrieval_search ORDER BY event_id').fetchall() == [
            (ids[0], 'configured-model'), (ids[1], None)]
    finally:
        storage.close()


def test_advice_is_for_exact_event_and_stats_omit_text_and_paths(journal):
    path, db = journal
    ids = []
    search(path, ids)
    search(path, ids)
    scores = [.1, .9, .8, .7, .6]
    log.record_advice(path, ids[0], model_id='abc123', scores=scores, position=2, elapsed_ms=17)
    rows = db.execute('SELECT event_id,model_id,laya_model,scores,suggested_position,elapsed_ms FROM retrieval_search ORDER BY event_id').fetchall()
    assert rows[0][:3] == (ids[0], 'model-a', 'abc123')
    assert json.loads(rows[0][3]) == scores and rows[0][4:] == (2, 17)
    assert rows[1] == (ids[1], 'model-a', None, None, None, None)
    assert 'private' not in str(rows)
    stats = log.stats(path)
    assert stats['searches'] == 2 and stats['advised'] == stats['changed_first'] == 1
    assert stats['feedback'] == {'used': 0, 'stale': 0, 'wrong': 0}
    db.execute('CREATE TABLE retrieval_feedback(event_id INTEGER, rank INTEGER, outcome TEXT, PRIMARY KEY(event_id, rank))')
    db.executemany('INSERT INTO retrieval_feedback VALUES (?,?,?)',
                   [(ids[0], 1, 'used'), (ids[0], 0, 'wrong'), (ids[1], 0, 'stale')])
    exported = subprocess.run([sys.executable, '-m', 'symbiosis_brain.retrieval_log', str(path)],
                              check=True, capture_output=True).stdout
    assert b'private' not in exported and b'.md' not in exported
    stats = json.loads(exported)
    assert stats['feedback'] == {'used': 1, 'stale': 1, 'wrong': 1}
    assert stats['suggestion_feedback'] == {'used': 1, 'stale': 0, 'wrong': 0}
    db.execute("UPDATE retrieval_event SET ts='2000-01-01' WHERE id=?", (ids[0],))
    assert log.rotate(path) == 1
    log.record_advice(path, ids[0], model_id='gone', scores=scores, position=2, elapsed_ms=1)
    assert db.execute('SELECT event_id FROM retrieval_search').fetchall() == [(ids[1],)]
    assert log.stats(path)['advised'] == 0


def test_advice_requires_explicit_local_configuration(journal, monkeypatch):
    from symbiosis_brain import advisory
    path, _ = journal
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('unexpected worker'))
    for value in (None, '', 'missing'):
        if value is not None:
            monkeypatch.setenv('SYMBIOSIS_BRAIN_LAYA_PYTHON', sys.executable)
            monkeypatch.setenv('SYMBIOSIS_BRAIN_LAYA_CHECKPOINT', value)
        assert advisory.advise('q', hits(), db_path=path, event_id=None) is None


@pytest.fixture
def worker(tmp_path, monkeypatch):
    from symbiosis_brain import advisory
    script = tmp_path / 'fixture.py'
    script.write_text('''import json, os, sys, time
assert sys.flags.isolated and os.environ['HF_HUB_OFFLINE']=='1'
print('a'*64, flush=True)
for i, line in enumerate(sys.stdin):
    request=json.loads(line)
    assert len(request['passages'])==5 and all('not a gist' not in p for p in request['passages'])
    if request['query']=='hang': time.sleep(10)
    if request['query']=='broken': print('[1,2]', flush=True); continue
    if request['query']=='tie': scores=[.8,.9,.7,.6,.5]
    else: scores=[.1,.9,.8,.7,.6] if i==0 else [.1,.2,.9,.8,.7]
    print(json.dumps(scores),flush=True)
''', encoding='utf8')
    monkeypatch.setattr(advisory, '_SCRIPT', script)
    monkeypatch.setenv('SYMBIOSIS_BRAIN_LAYA_PYTHON', sys.executable)
    monkeypatch.setenv('SYMBIOSIS_BRAIN_LAYA_CHECKPOINT', str(tmp_path))
    advisory.close()
    try:
        yield advisory
    finally:
        advisory.close()


def test_cold_then_resident_scores_only_first_five_and_never_mutates_hits(journal, worker, monkeypatch):
    path, db = journal
    ids = []
    search(path, ids)
    candidates = hits()
    assert worker.advise('private query', candidates, db_path=path, event_id=ids[0]) is None
    assert worker._worker.ready.wait(5)
    assert worker.advise('private query', candidates, db_path=path, event_id=ids[0]) == 2
    assert candidates == hits()
    model, raw, position, ms = db.execute(
        'SELECT laya_model,scores,suggested_position,elapsed_ms FROM retrieval_search').fetchone()
    assert (model, json.loads(raw), position) == ('a'*64, [.1, .9, .8, .7, .6], 2)
    assert ms >= 0
    assert worker.advise('again', candidates, db_path=path, event_id=None) == 3
    assert worker.advise('tie', candidates, db_path=path, event_id=None) == 1
    assert worker.advise('q', [], db_path=path, event_id=None) is None
    monkeypatch.delenv('SYMBIOSIS_BRAIN_LAYA_PYTHON')
    assert worker.advise('q', candidates, db_path=path, event_id=None) is None


@pytest.mark.parametrize('query', ['hang', 'broken'])
def test_failed_worker_does_not_block_recall_or_leak_late_replies(journal, worker, monkeypatch, query):
    import time
    path, db = journal
    ids = []
    search(path, ids)
    monkeypatch.setattr(worker, '_TIMEOUT', .1)
    assert worker.advise(query, hits(), db_path=path, event_id=ids[0]) is None
    assert worker._worker.ready.wait(5)
    before = time.monotonic()
    assert worker.advise(query, hits(), db_path=path, event_id=ids[0]) is None
    assert time.monotonic() - before < 1
    assert db.execute('SELECT scores FROM retrieval_search').fetchone() == (None,)
    assert worker.advise('after', hits(), db_path=path, event_id=None) is None


def test_exact_passage_format_and_cap():
    from symbiosis_brain.advisory import _passage
    assert _passage({'title': ' Rain ', 'gist': ' RAIN sensor '}) == 'RAIN sensor'
    assert _passage({'title': ' Wind ', 'gist': ' Offshore '}) == 'Wind — Offshore'
    assert len(_passage({'title': 'Wind', 'gist': 'x' * 500})) == 390


def test_excessive_tokens_skip_entire_batch_before_prediction():
    from symbiosis_brain._laya_worker import _score

    def encode(state):
        return {'state_tokens_dropped': int(state.endswith('long'))}

    def predict(states):
        pytest.fail('must not score truncated input')

    assert _score('query', ['short', 'long'], encode, predict) is None


def test_read_only_stats_on_prior_journal_do_not_create_advice_table(journal):
    path, db = journal
    db.execute("INSERT INTO retrieval_event(ts, source) VALUES ('2001-01-01', 'mcp_search')")
    db.execute('CREATE TABLE retrieval_feedback(event_id INTEGER, rank INTEGER, outcome TEXT)')
    db.execute("INSERT INTO retrieval_feedback VALUES (1, 0, 'used')")
    stats = log.stats(path)
    assert stats['searches'] == stats['feedback']['used'] == 1
    assert stats['advised'] == stats['suggestion_feedback']['used'] == 0
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='retrieval_search'").fetchone()


def test_advice_contention_does_not_break_next_search(journal, worker):
    path, db = journal
    ids = []
    search(path, ids)
    assert worker.advise('private query', hits(), db_path=path, event_id=ids[0]) is None
    assert worker._worker.ready.wait(5)
    db.execute('BEGIN IMMEDIATE')
    try:
        assert worker.advise('private query', hits(), db_path=path, event_id=ids[0]) == 2
    finally:
        db.execute('ROLLBACK')
    search(path, ids)
    assert worker.advise('private query', hits(), db_path=path, event_id=ids[1]) == 3
    assert db.execute('SELECT suggested_position FROM retrieval_search ORDER BY event_id').fetchall() == [(None,), (3,)]


def test_stats_count_rated_searches_once_and_keep_model_ids_private(journal):
    path, db = journal
    ids = []
    for _ in range(5):
        search(path, ids)
    models = ['intfloat/multilingual-e5-small-int8', 'intfloat/multilingual-e5-small-int8',
              'ibm-granite/granite-embedding-97m-multilingual-r2-int8', 'private/model-path', '']
    db.executemany('UPDATE retrieval_search SET model_id=? WHERE event_id=?', zip(models, ids))
    db.execute("INSERT INTO retrieval_event(ts, source) VALUES ('2001-01-01', 'mcp_search')")
    search(path, [], source='hook_prompt')
    db.execute('CREATE TABLE retrieval_feedback(event_id INTEGER, rank INTEGER, outcome TEXT)')
    db.executemany('INSERT INTO retrieval_feedback VALUES (?,?,?)',
                   [(ids[0], 0, 'used'), (ids[0], 1, 'stale'), (ids[2], 0, 'wrong'),
                    (ids[3], 0, 'private/invalid')])
    stats = log.stats(path)
    assert stats['searches'] == 6 and stats['feedback'] == {'used': 1, 'stale': 1, 'wrong': 1}
    buckets = stats['by_model']
    assert set(buckets) == {'E5', 'Granite', 'other', 'unknown'}
    assert buckets['E5'] == dict(searches=2, rated=1, ratings=2, feedback=dict(used=1, stale=1, wrong=0))
    assert buckets['Granite'] == dict(searches=1, rated=1, ratings=1, feedback=dict(used=0, stale=0, wrong=1))
    assert buckets['other']['searches'] == 1 and buckets['other']['rated'] == 0
    assert buckets['unknown']['searches'] == 2 and buckets['unknown']['ratings'] == 0
    assert 'private' not in json.dumps(stats) and 'intfloat' not in json.dumps(stats)


def test_empty_and_legacy_journals_have_no_implicit_negative_ratings(journal):
    path, db = journal
    buckets = log.stats(path)['by_model']
    assert len(buckets) == 4 and all(b['searches'] == b['rated'] == 0 for b in buckets.values())
    db.execute("INSERT INTO retrieval_event(ts, source) VALUES ('2001-01-01', 'mcp_search')")
    assert log.stats(path)['by_model']['unknown'] == dict(
        searches=1, rated=0, ratings=0, feedback=dict(used=0, stale=0, wrong=0))
    db.execute('CREATE TABLE retrieval_feedback(event_id INTEGER, rank INTEGER, outcome TEXT)')
    db.execute("INSERT INTO retrieval_feedback VALUES (1, 0, 'used')")
    assert log.stats(path)['by_model']['unknown']['rated'] == 1
    assert log.stats(path)['by_model']['unknown']['feedback']['used'] == 1

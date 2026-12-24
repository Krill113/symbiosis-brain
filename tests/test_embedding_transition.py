import pytest

from symbiosis_brain import search


BGE = "BAAI/bge-small-en-v1.5"
E5 = "intfloat/multilingual-e5-small-int8"


@pytest.mark.parametrize(("stored", "requested", "rollback", "expected"), [
    (None, None, False, E5),
    (None, BGE, False, E5),
    (BGE, None, False, E5),
    (BGE, BGE, False, E5),
    (E5, BGE, False, E5),
    ("custom", BGE, False, "custom"),
    ("custom", None, False, "custom"),
    (BGE, "custom", False, "custom"),
    (E5, BGE, True, BGE),
    (BGE, None, True, BGE),
    (BGE, E5, True, E5),
    (E5, None, True, E5),
    (E5, BGE.lower(), True, E5),
    (BGE.lower(), None, False, E5),
])
def test_select_embedding_model(stored, requested, rollback, expected):
    assert search.select_embedding_model(stored, requested, rollback=rollback) == expected


@pytest.fixture
def fake_weights(monkeypatch):
    vectors = {BGE: [1.0, 0.0] + [0.0] * 382, E5: [0.0, 1.0] + [0.0] * 382}
    exercised = []

    def documents(texts, model):
        exercised.append(model)
        return [vectors[model] for _ in texts]

    monkeypatch.setattr(search, "_embed_documents", documents)
    monkeypatch.setattr(search, "_embed_query", lambda text, model: vectors[model])
    return exercised


@pytest.fixture
def legacy_vault(tmp_vault, db_path, fake_weights):
    from symbiosis_brain import server
    from symbiosis_brain.storage import Storage

    (tmp_vault / "wiki" / "fruit.md").write_text("# Fruit\n\nSynthetic apples and pears.\n", encoding="utf-8")
    store = Storage(db_path)
    store.set_schema_version("embedding_model", BGE)
    store.close()
    # Seed without using startup's model-selection policy.
    from symbiosis_brain.sync import VaultSync

    store = Storage(db_path)
    VaultSync(tmp_vault, store).sync_all()
    search.SearchEngine(store).index_all()
    store.close()
    fake_weights.clear()
    yield tmp_vault, db_path
    if server._storage is not None:
        server._storage.close()
        server._storage = None


def state(store):
    return (store.get_schema_version("embedding_model"),
            [tuple(row) for row in store._conn.execute("SELECT path, embedding FROM notes_vec ORDER BY path")])


@pytest.mark.parametrize("request_legacy", [False, True])
def test_legacy_rebuilds_once_even_with_a_stale_request(legacy_vault, fake_weights, monkeypatch, request_legacy):
    from symbiosis_brain import server

    vault, _ = legacy_vault
    if request_legacy:
        monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", BGE)
    server._init(vault)
    assert state(server._storage)[0] == E5
    assert [row["path"] for row in server._search.search_vector("fruit")] == ["wiki/fruit.md"]
    assert fake_weights.count(E5) == 1
    snapshot = state(server._storage)
    server._storage.close()
    server._init(vault)
    assert state(server._storage) == snapshot
    assert fake_weights.count(E5) == 1


def test_deliberate_rollback_survives_restart_until_an_explicit_switch(legacy_vault, monkeypatch):
    from symbiosis_brain import server

    vault, _ = legacy_vault
    server._init(vault)
    assert state(server._storage)[0] == E5
    server._storage.close()
    monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", BGE)
    monkeypatch.setenv("SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE", "1")
    server._init(vault)
    assert state(server._storage)[0] == BGE
    server._storage.close()
    monkeypatch.delenv("SYMBIOSIS_BRAIN_EMBED_MODEL")
    monkeypatch.delenv("SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE")
    server._init(vault)
    assert state(server._storage)[0] == BGE
    server._storage.close()
    monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", E5)
    server._init(vault)
    assert state(server._storage)[0] == E5
    server._storage.close()
    monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", BGE)
    server._init(vault)
    assert state(server._storage)[0] == E5


def test_unlabelled_vectors_are_not_used_or_relabelled(legacy_vault, fake_weights):
    from symbiosis_brain import server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    store = Storage(db_path)
    store._conn.execute("DELETE FROM schema_version WHERE key='embedding_model'")
    unknown = search.SearchEngine(store)
    assert unknown.model_name == E5
    assert unknown.search_vector("fruit") == []
    before = state(store)[1]
    store.close()
    server._init(vault)
    assert state(server._storage)[0] == E5
    assert state(server._storage)[1] != before
    assert fake_weights == [E5]


@pytest.mark.parametrize("fault", ["missing", "width", "count", "nan", "unscaled", "query", "disk"])
def test_failed_publication_preserves_old_vector_bytes_and_paths(legacy_vault, monkeypatch, fault):
    import asyncio
    import sqlite3

    from symbiosis_brain import server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    store = Storage(db_path)
    search.SearchEngine(store)
    before = state(store)
    store.close()
    docs = search._embed_documents

    def embed(texts, model):
        if model == E5:
            if fault == "missing":
                raise OSError("weights unavailable")
            if fault == "width":
                return [[1.0] for _ in texts]
            if fault == "count":
                return []
            if fault == "nan":
                return [[float("nan")] * 384 for _ in texts]
            if fault == "unscaled":
                return [[1.0] * 384 for _ in texts]
        return docs(texts, model)

    monkeypatch.setattr(search, "_embed_documents", embed)
    if fault == "query":
        monkeypatch.setattr(search, "_embed_query", lambda *args: [0.0] * 384)
    if fault == "disk":
        real_connect = sqlite3.connect

        class DiskError(sqlite3.Connection):
            def executemany(self, sql, rows, /):
                if "INSERT INTO notes_vec" in sql:
                    super().executemany(sql, rows)
                    raise sqlite3.OperationalError("database or disk is full")
                return super().executemany(sql, rows)

        monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real_connect(*a, **k, factory=DiskError))
    server._init(vault)
    assert state(server._storage) == before
    status = asyncio.run(server.call_tool("brain_status", {}))[0].text
    assert f"Active embedding model: {BGE}" in status
    assert "transition pending" in status.lower()
    guest = Storage(db_path)
    guest.close()


@pytest.mark.parametrize("busy", [False, True])
def test_edit_during_embedding_invalidates_only_changed_vectors(legacy_vault, monkeypatch, busy):
    import sqlite3

    from symbiosis_brain import server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    (vault / "wiki" / "stable.md").write_text("# Stable\n\nSynthetic unchanged note.\n", encoding="utf-8")
    store = Storage(db_path)
    from symbiosis_brain.sync import VaultSync

    VaultSync(vault, store).sync_all()
    search.SearchEngine(store).index_all()
    stable_blob = dict(state(store)[1])["wiki/stable.md"]
    store.close()
    docs = search._embed_documents
    writer = None
    edits = 0
    legacy_available = False
    new_vector = [0.0, 1.0] + [0.0] * 382

    def edit(texts, model):
        nonlocal writer, edits
        if model == BGE:
            if not legacy_available:
                raise OSError("legacy document weights unavailable")
            return [new_vector for _ in texts]
        if edits:
            raise OSError("target document weights unavailable on restart")
        edits += 1
        writer = sqlite3.connect(db_path, isolation_level=None)
        if busy:
            writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE notes SET content='edited during embedding' WHERE path='wiki/fruit.md'")
        if not busy:
            writer.close()
            writer = None
        return docs(texts, model)

    monkeypatch.setattr(search, "_embed_documents", edit)
    monkeypatch.setattr(search, "_embed_query", lambda text, model: new_vector)
    try:
        server._init(vault)
        assert state(server._storage)[0] == BGE
        if writer is not None:
            writer.commit()
            writer.close()
            writer = None
            assert server._storage.get_schema_version(search.TRANSITION_DIRTY_KEY) == 1
            assert "wiki/fruit.md" in dict(state(server._storage)[1])
        else:
            assert state(server._storage)[1] == [("wiki/stable.md", stable_blob)]
        assert server._storage.get_note("wiki/fruit.md")["content"] == "edited during embedding"
        assert "wiki/fruit.md" not in {n["path"] for n in server._search.search_vector("phrase")}
        server._storage.close()

        server._init(vault)
        assert state(server._storage) == (BGE, [("wiki/stable.md", stable_blob)])
        assert server._storage.get_schema_version(search.TRANSITION_DIRTY_KEY) is None
        assert [n["path"] for n in server._search.search_vector("phrase")] == ["wiki/stable.md"]
        server._storage.close()

        legacy_available = True
        server._init(vault)
        hits = {n["path"]: n["_distance"] for n in server._search.search_vector("phrase")}
        assert hits["wiki/fruit.md"] == 0.0 and hits["wiki/stable.md"] > 0.0
        assert dict(state(server._storage)[1])["wiki/stable.md"] == stable_blob
    finally:
        if writer is not None:
            writer.close()


def test_pending_transition_never_serves_old_vectors_for_changed_notes_after_restart(legacy_vault, monkeypatch):
    import asyncio

    from symbiosis_brain import server
    from symbiosis_brain.storage import Storage
    from symbiosis_brain.sync import VaultSync

    vault, db_path = legacy_vault
    old_vec = [1.0] + [0.0] * 383
    new_vec = [0.0, 1.0] + [0.0] * 382
    for name in ("stable", "rename", "remove"):
        (vault / "wiki" / f"{name}.md").write_text(f"# {name}\n\nOriginal text.\n", encoding="utf-8")
    store = Storage(db_path)
    VaultSync(vault, store).sync_all()
    search.SearchEngine(store).index_all()
    old_rows = dict(state(store)[1])
    store.close()

    (vault / "wiki" / "fruit.md").write_text("# Fruit\n\nA changed vocabulary.\n", encoding="utf-8")
    (vault / "wiki" / "rename.md").rename(vault / "wiki" / "renamed.md")
    (vault / "wiki" / "remove.md").unlink()
    (vault / "wiki" / "added.md").write_text("# Added\n\nA changed vocabulary.\n", encoding="utf-8")
    legacy_available = False

    def documents(texts, model):
        if model == E5 or not legacy_available:
            raise OSError("offline fixture: document weights unavailable")
        return [new_vec if "changed vocabulary" in text else old_vec for text in texts]

    monkeypatch.setattr(search, "_embed_documents", documents)
    monkeypatch.setattr(search, "_embed_query", lambda text, model: new_vec)
    for _ in range(2):
        server._init(vault)
        model, rows = state(server._storage)
        rows = dict(rows)
        assert model == BGE
        assert rows["wiki/stable.md"] == old_rows["wiki/stable.md"]
        assert not {"wiki/fruit.md", "wiki/added.md", "wiki/rename.md", "wiki/remove.md"} & rows.keys()
        assert "wiki/stable.md" in {n["path"] for n in server._search.search_vector("phrase")}
        status = asyncio.run(server.call_tool("brain_status", {}))[0].text
        assert "transition pending" in status.lower()
        assert "no (path drift)" in status
        server._storage.close()

    legacy_available = True
    server._init(vault)
    model, rows = state(server._storage)
    rows = dict(rows)
    assert model == BGE
    assert rows.keys() == {"wiki/fruit.md", "wiki/added.md", "wiki/stable.md", "wiki/renamed.md"}
    assert rows["wiki/fruit.md"] != old_rows["wiki/fruit.md"]
    assert rows["wiki/renamed.md"] == old_rows["wiki/rename.md"]
    hits = {n["path"]: n["_distance"] for n in server._search.search_vector("phrase")}
    assert hits["wiki/fruit.md"] == hits["wiki/added.md"] == 0.0
    assert hits["wiki/stable.md"] > 0.0


def test_old_open_connection_defers_then_allows_a_single_restart(legacy_vault, fake_weights):
    import asyncio
    import sqlite3

    from symbiosis_brain import server

    vault, db_path = legacy_vault
    old = sqlite3.connect(db_path, isolation_level=None)
    try:
        old.execute("SELECT count(*) FROM notes").fetchone()
        server._init(vault)
        assert state(server._storage)[0] == BGE
        assert not fake_weights
        status = asyncio.run(server.call_tool("brain_status", {}))[0].text
        assert "close" in status.lower() and "restart" in status.lower()
        guest = sqlite3.connect(db_path, isolation_level=None, timeout=0.1)
        try:
            assert guest.execute("SELECT count(*) FROM notes").fetchone()[0] == 1
        finally:
            guest.close()
    finally:
        old.close()
    server._storage.close()
    server._init(vault)
    assert state(server._storage)[0] == E5


@pytest.mark.parametrize("pinned", [False, True])
def test_stale_engine_cannot_query_or_write_after_model_change(legacy_vault, monkeypatch, pinned):
    from symbiosis_brain.storage import Storage

    _, db_path = legacy_vault
    reader = Storage(db_path)
    engine = search.SearchEngine(reader, model_name=BGE if pinned else None)
    writer = Storage(db_path)
    writer.set_schema_version("embedding_model", E5)
    try:
        before = state(reader)
        engine.index_note("wiki/foreign.md", "stale model")
        assert state(reader) == before
        assert engine.search_vector("fruit") == []
    finally:
        writer.close()
        reader.close()


def test_full_rebuild_rejects_a_concurrent_note_change(legacy_vault, monkeypatch):
    from symbiosis_brain.storage import Storage

    _, db_path = legacy_vault
    reader, writer = Storage(db_path), Storage(db_path)
    try:
        engine = search.SearchEngine(reader)
        search._load_vector_extension(writer._conn)
        embed = search._embed_documents

        def edit(texts, model):
            with writer.transaction('IMMEDIATE'):
                writer._conn.execute("UPDATE notes SET content='new text' WHERE path='wiki/fruit.md'")
                writer._conn.execute("DELETE FROM notes_vec WHERE path='wiki/fruit.md'")
            return embed(texts, model)

        monkeypatch.setattr(search, '_embed_documents', edit)
        with pytest.raises(RuntimeError, match='changed'):
            engine.index_all()
        assert not reader._conn.execute("SELECT 1 FROM notes_vec WHERE path='wiki/fruit.md'").fetchone()
    finally:
        writer.close()
        reader.close()


def test_model_is_rechecked_after_embedding_before_vector_write(legacy_vault, monkeypatch):
    from symbiosis_brain.storage import Storage

    _, db_path = legacy_vault
    reader = Storage(db_path)
    engine = search.SearchEngine(reader)
    writer = Storage(db_path)
    embed = search._embed_documents
    before = state(reader)[1]

    def migrate(texts, model):
        writer.set_schema_version("embedding_model", E5)
        return embed(texts, model)

    monkeypatch.setattr(search, "_embed_documents", migrate)
    try:
        engine.index_note("wiki/foreign.md", "model switched after preflight")
        assert state(reader) == (E5, before)
    finally:
        writer.close()
        reader.close()


def test_full_sync_does_not_report_embeddings_when_engine_is_stale(legacy_vault, monkeypatch):
    import asyncio
    import json

    from symbiosis_brain import action_rules, server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    monkeypatch.setenv("SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE", "1")
    monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", BGE)
    server._init(vault)
    assert state(server._storage)[0] == BGE
    store = Storage(db_path)
    store.set_schema_version("embedding_model", E5)
    store.close()
    monkeypatch.setattr(action_rules, "compile_action_rules", lambda *_: None)
    response = asyncio.run(server.call_tool("brain_sync", {"full": True}))[0].text
    assert json.loads(response.removeprefix("Sync complete: "))["repaired"]["embedded"] == 0


def _change_note_with_stable_control(vault, db_path):
    from symbiosis_brain.storage import Storage
    from symbiosis_brain.sync import VaultSync

    (vault / "wiki" / "stable.md").write_text("# Stable\n\nSynthetic unchanged note.\n", encoding="utf-8")
    store = Storage(db_path)
    try:
        VaultSync(vault, store).sync_all()
        search.SearchEngine(store).index_all()
        stable = dict(state(store)[1])["wiki/stable.md"]
    finally:
        store.close()
    (vault / "wiki" / "fruit.md").write_text("# Fruit\n\nReplacement satsuma.\n", encoding="utf-8")
    return stable


@pytest.mark.parametrize("startup", [True, False])
def test_sync_without_sqlite_vec_recovers_dirty_paths(legacy_vault, monkeypatch, startup):
    import asyncio
    import sqlite3

    from symbiosis_brain import action_rules, server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    monkeypatch.setenv("SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE", "1")
    monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", BGE)
    monkeypatch.setattr(action_rules, "compile_action_rules", lambda *_: None)
    server._init(vault)  # Commit BGE rollback provenance before testing sync recovery.
    if startup:
        server._storage.close()
    stable = _change_note_with_stable_control(vault, db_path)
    load = search._load_vector_extension
    offline = True

    def load_vec(conn):
        if offline:
            raise sqlite3.OperationalError("synthetic sqlite-vec unavailable")
        load(conn)

    monkeypatch.setattr(search, "_load_vector_extension", load_vec)
    if startup:
        server._init(vault)
    else:
        response = asyncio.run(server.call_tool("brain_sync", {}))[0].text
        assert "vector_index_degraded" in response
    assert [n["path"] for n in server._search.search_fts("satsuma")] == ["wiki/fruit.md"]
    assert server._storage.get_schema_version(search.TRANSITION_DIRTY_KEY) == 1
    assert "disabled (FTS only)" in asyncio.run(server.call_tool("brain_status", {}))[0].text
    offline = False
    reader = Storage(db_path)
    try:
        assert search.SearchEngine(reader).search_vector("satsuma") == []
    finally:
        reader.close()
    server._storage.close()

    vector = [0.0, 1.0] + [0.0] * 382
    monkeypatch.setattr(search, "_embed_documents", lambda texts, model: [vector for _ in texts])
    monkeypatch.setattr(search, "_embed_query", lambda text, model: vector)
    server._init(vault)
    assert server._storage.get_schema_version(search.TRANSITION_DIRTY_KEY) is None
    assert dict(state(server._storage)[1])["wiki/stable.md"] == stable
    hits = {n["path"]: n["_distance"] for n in server._search.search_vector("satsuma")}
    assert hits["wiki/fruit.md"] == 0.0 < hits["wiki/stable.md"]


@pytest.mark.parametrize("full", [False, True])
def test_brain_sync_never_serves_stale_vectors_when_embedding_fails(legacy_vault, monkeypatch, full):
    import asyncio

    from symbiosis_brain import action_rules, server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    monkeypatch.setenv("SYMBIOSIS_BRAIN_KEEP_LEGACY_BGE", "1")
    monkeypatch.setenv("SYMBIOSIS_BRAIN_EMBED_MODEL", BGE)
    server._init(vault)
    stable = _change_note_with_stable_control(vault, db_path)
    monkeypatch.setattr(action_rules, "compile_action_rules", lambda *_: None)

    def unavailable(*args):
        raise OSError("synthetic document weights unavailable")

    monkeypatch.setattr(search, "_embed_documents", unavailable)
    response = asyncio.run(server.call_tool("brain_sync", {"full": full}))[0].text
    reader = Storage(db_path)
    try:
        engine = search.SearchEngine(reader)
        assert state(reader) == (BGE, [("wiki/stable.md", stable)])
        assert [n["path"] for n in engine.search_fts("satsuma")] == ["wiki/fruit.md"]
        assert [n["path"] for n in engine.search_vector("satsuma")] == ["wiki/stable.md"]
        assert "vector" in response.lower() and "degraded" in response.lower()
        status = asyncio.run(server.call_tool("brain_status", {}))[0].text
        assert "degraded" in status.lower() and "no (path drift)" in status
    finally:
        reader.close()


def test_model_check_and_knn_use_one_read_snapshot(legacy_vault, monkeypatch):
    from symbiosis_brain.storage import Storage

    _, db_path = legacy_vault
    reader = Storage(db_path)
    engine = search.SearchEngine(reader)
    writer = Storage(db_path)
    original = reader.get_schema_version
    checks = 0

    def switch_after_snapshot(key):
        nonlocal checks
        model = original(key)
        if key != "embedding_model":
            return model
        checks += 1
        if checks == 2:
            writer.set_schema_version("embedding_model", E5)
            writer._conn.execute("DELETE FROM notes")
            search.SearchEngine(writer).delete_vec("wiki/fruit.md")
        return model

    monkeypatch.setattr(reader, "get_schema_version", switch_after_snapshot)
    try:
        assert [row["path"] for row in engine.search_vector("fruit")] == ["wiki/fruit.md"]
        assert writer.get_schema_version("embedding_model") == E5
        assert engine.search_vector("fruit") == []
    finally:
        writer.close()
        reader.close()


_CHILD = """
import os, sqlite3, sys, time
from pathlib import Path
from symbiosis_brain import search, server
vault = Path(sys.argv[1])
mode = sys.argv[2]
if mode == 'compete':
    search._TRANSITION_LOCK_WAIT_S = 0.25
search._embed_query = lambda *a: [0.0, 1.0] + [0.0] * 382

def embed(texts, model):
    if mode == 'pause':
        (vault / 'embedding').touch()
        for _ in range(300):
            if (vault / 'resume').exists():
                break
            time.sleep(0.02)
        else:
            raise RuntimeError('timed out waiting for test')
    return [[0.0, 1.0] + [0.0] * 382 for _ in texts]

search._embed_documents = embed
if mode == 'die':
    real_connect = sqlite3.connect
    def connect(*a, **k):
        conn = real_connect(*a, **k)
        def stop_after_model_written(sql):
            if sql == 'COMMIT' and conn.execute(
                \'SELECT version FROM schema_version WHERE key="embedding_model"\'
            ).fetchone()[0] == 'intfloat/multilingual-e5-small-int8':
                os._exit(73)
        conn.set_trace_callback(stop_after_model_written)
        return conn
    sqlite3.connect = connect
server._init(vault)
if mode == 'compete':
    import asyncio
    response = asyncio.run(server.call_tool('brain_status', {}))[0].text
    print('DEFERRED' if server._storage is None and 'restart' in response.lower() else 'OPEN', flush=True)
    sys.stdin.readline()  # An MCP host stays alive after its first tool call.
else:
    print(server._storage.get_schema_version('embedding_model'))
if server._storage is not None:
    server._storage.close()
"""


def test_process_death_rolls_back_vec_and_metadata_then_restarts(legacy_vault):
    import subprocess
    import sys

    from symbiosis_brain import server
    from symbiosis_brain.storage import Storage

    vault, db_path = legacy_vault
    child = [sys.executable, "-B", "-c", _CHILD, str(vault)]
    result = subprocess.run(child + ["die"], capture_output=True, timeout=15)
    assert result.returncode == 73, result.stderr.decode("utf-8")
    store = Storage(db_path)
    search.SearchEngine(store)
    try:
        assert state(store)[0] == BGE
        assert [path for path, _ in state(store)[1]] == ["wiki/fruit.md"]
        assert state(store)[1][0][1][:8] == b"\x00\x00\x80?\x00\x00\x00\x00"
    finally:
        store.close()
    server._init(vault)
    assert state(server._storage)[0] == E5


def test_simultaneous_start_defers_with_bounded_recovery(legacy_vault):
    import subprocess
    import sys
    import time
    from concurrent.futures import ThreadPoolExecutor

    vault, _ = legacy_vault
    child = [sys.executable, "-B", "-c", _CHILD, str(vault)]
    with subprocess.Popen(child + ["pause"], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first:
        second = None
        try:
            until = time.monotonic() + 10
            while time.monotonic() < until and not (vault / "embedding").exists() and first.poll() is None:
                time.sleep(0.02)
            assert (vault / "embedding").exists(), "first startup never began embedding"
            second = subprocess.Popen(child + ["compete"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(second.stdout.readline)
                try:
                    competitor_mode = pending.result(timeout=5).decode("utf-8").strip()
                finally:
                    if not pending.done():
                        second.kill()  # Bound cleanup of the disposable test child.
            assert second.poll() is None
            (vault / "resume").touch()
            out, err = first.communicate(timeout=10)
            assert first.returncode == 0, err.decode("utf-8")
            assert out.decode("utf-8").strip() == E5
            assert competitor_mode == "DEFERRED"
        finally:
            if first.poll() is None:
                first.kill()
                first.communicate(timeout=5)
            if second is not None:
                if not second.stdin.closed:
                    second.stdin.close()
                try:
                    second.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    second.kill()
                    second.wait(timeout=5)
                finally:
                    second.stdout.close()
                    second.stderr.close()
    retry = subprocess.run(child + ["retry"], capture_output=True, timeout=10, check=True)
    assert retry.stdout.decode("utf-8").strip() == E5

"""Real guarded MCP writes against a synthetic vault, including spawned writers."""
import asyncio
import builtins
import json
import hashlib
import multiprocessing as mp
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from symbiosis_brain import search, server, write_lock

PATH = "wiki/sample.md"
ARGS = dict(path=PATH, title="Sample", body="## Updates\nOriginal", gist="Sample note")


def revision(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def embedding(texts, _model):
    import struct

    vectors = []
    for text in texts:
        vector = list(hashlib.sha256(text.encode()).digest()) * 12
        norm = sum(v * v for v in vector) ** 0.5
        # Match FastEmbed's float32 output so byte-exact assertions stay exact.
        fmt = f"<{len(vector)}f"
        vectors.append(list(struct.unpack(fmt, struct.pack(fmt, *(v / norm for v in vector)))))
    return vectors


@pytest.fixture
def vault(tmp_vault_with_taxonomy, monkeypatch):
    monkeypatch.setattr(search, "_embed_documents", embedding)
    monkeypatch.setattr(write_lock, "LOCK_DIR", tmp_vault_with_taxonomy / ".index")
    server._init(tmp_vault_with_taxonomy)
    yield tmp_vault_with_taxonomy
    server._storage.close()
    for name in ("_storage", "_search", "_sync", "_graph", "_temporal", "_linter", "_vault_path"):
        setattr(server, name, None)


def call(tool, **args):
    return asyncio.run(server.call_tool(tool, args))[0].text


def snapshot(vault):
    path = vault / PATH
    return (path.read_bytes() if path.is_file() else None,
            server._storage.get_note(PATH), server._storage.get_reference_relations(),
            server._storage._conn.execute("SELECT embedding FROM notes_vec WHERE path=?", (PATH,)).fetchone(),
            (vault / "log.md").read_bytes() if (vault / "log.md").exists() else None)


def test_write_mode_contract(vault):
    schema = next(t.inputSchema for t in asyncio.run(server.list_tools()) if t.name == "brain_write")
    assert schema["properties"]["mode"]["enum"] == ["create", "replace"]
    assert "expected_revision" in schema["properties"]
    for extra in ({"mode": "wrong"}, {"mode": "replace"}, {"mode": "replace", "expected_revision": "0"*64},
                  {"mode": "replace", "expected_revision": "bad"}, {"expected_revision": None}):
        before = snapshot(vault)
        assert call("brain_write", **(ARGS | extra)).startswith("Error:")
        assert snapshot(vault) == before
    assert call("brain_write", **ARGS).startswith("Saved:")
    before = snapshot(vault)
    assert call("brain_write", **ARGS).startswith("Error: WRITE_CREATE_CONFLICT")
    assert snapshot(vault) == before


def test_replace_effective_metadata(vault):
    assert call("brain_write", **(ARGS | {"tags": ["old"], "scope": "beta"})).startswith("Saved:")
    note = vault / PATH
    rev = revision(note)
    args = dict(path=PATH, title="Changed", body="New", mode="replace", expected_revision=rev)
    before = snapshot(vault)
    assert call("brain_write", **(args | {"gist": ""})).startswith("Error:")
    assert snapshot(vault) == before
    note.write_bytes(note.read_bytes())  # byte-identical state has the same revision
    assert call("brain_write", **(args | {"tags": [], "model": "test-model"})).startswith("Saved:")
    assert b"gist: Sample note" in note.read_bytes() and b"scope: beta" in note.read_bytes()
    assert b"tags:" not in note.read_bytes() and b"test-model" in note.read_bytes()


@pytest.mark.parametrize("path", ["log.md", "wiki/README.md", "wiki/CLAUDE.md", "MEMORY.md",
                                  ".hidden/a.md", ".hidden.md", "alpha/files/a.md", "wiki/directory.md"])
def test_managed_note_namespace(vault, path):
    (vault / "wiki/directory.md").mkdir()
    assert call("brain_write", **ARGS).startswith("Saved:")
    before = snapshot(vault)
    files = {p: p.read_bytes() for p in vault.rglob("*.md") if p.is_file()}
    for tool, args in [("brain_write", ARGS), ("brain_append", {"section": "Updates", "content": "Append"}),
                       ("brain_patch", {"anchor": "Original", "replacement": "Edited"})]:
        assert call(tool, **(args | {"path": path})).startswith("Error:")
    assert snapshot(vault) == before
    assert {p: p.read_bytes() for p in vault.rglob("*.md") if p.is_file()} == files
    assert server._storage.get_note(path) is None


@pytest.mark.parametrize("outside", [False, True])
def test_managed_note_namespace_rejects_symlink(vault, outside):
    assert call("brain_write", **ARGS).startswith("Saved:")
    target = vault.parent / "outside.md" if outside else vault / PATH
    if outside:
        target.write_bytes(b"outside bytes")
    original = target.read_bytes()
    link = vault / "wiki/link.md"
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    before = snapshot(vault)
    assert call("brain_write", **(ARGS | {"path": "wiki/link.md"})).startswith("Error:")
    assert link.is_symlink() and target.read_bytes() == original
    assert server._storage.get_note("wiki/link.md") is None and snapshot(vault) == before


@pytest.mark.parametrize("tool,extra", [("brain_append", {"section": "Updates", "content": "Appended"}),
                                        ("brain_patch", {"anchor": "Original", "replacement": "Patched"})])
def test_stale_replace_after_mutation(vault, tool, extra):
    assert call("brain_write", **ARGS).startswith("Saved:")
    stale = revision(vault / PATH)
    assert not call(tool, path=PATH, **extra).startswith("Error:")
    before = snapshot(vault)
    assert call("brain_write", **(ARGS | {"mode": "replace", "expected_revision": stale})).startswith(
        "Error: WRITE_REVISION_CONFLICT"
    )
    assert snapshot(vault) == before


def child(vault, args, ready, start, observed, release, response, winner, first_log=False, tool="brain_write"):
    import symbiosis_brain

    assert Path(symbiosis_brain.__file__).resolve().parents[2] == Path(__file__).resolve().parents[1]
    assert vault == vault.resolve() and (vault / ".index").is_dir()
    write_lock.LOCK_DIR = vault / ".index"
    original_publish = server.atomic_write_text
    original_open = os.open
    original_exists = Path.exists
    original_builtin_open = builtins.open

    def publish(*a, **kw):
        observed.send(("before-publish", a[1].encode("utf-8")))
        assert release.wait(15)
        return original_publish(*a, **kw)

    def pause_log():
        observed.send("before-log")
        assert release.wait(15)

    def exists(path):
        result = original_exists(path)
        if path == vault / "log.md" and not result:
            pause_log()
        return result

    def builtin_open(path, mode="r", *a, **kw):
        if path == vault / "log.md" and mode == "a+":
            pause_log()
        return original_builtin_open(path, mode, *a, **kw)

    def observe_open(path, flags, *a, **kw):
        try:
            return original_open(path, flags, *a, **kw)
        except FileExistsError:
            if Path(path).name.startswith("sb-write-"):
                observed.send(Path(path).name)
            raise

    with patch.object(search, "_embed_documents", embedding):
        server._init(vault)
        ready.set()
        assert start.wait(20)
        if winner and first_log:
            with patch.object(Path, "exists", exists), patch.object(builtins, "open", builtin_open):
                response.send(call(tool, **args))
        else:
            with (patch.object(server, "atomic_write_text", publish) if winner
                  else patch.object(os, "open", observe_open)):
                response.send(call(tool, **args))
            if first_log:
                observed.send("finished")
        server._storage.close()


@pytest.mark.parametrize("mode,alias", [("create", PATH), ("replace", PATH),
                                        ("create", "wiki/./sample.md"), ("append", PATH), ("patch", PATH),
                                        pytest.param("create", "WIKI/SAMPLE.MD", marks=pytest.mark.skipif(
                                            os.name != "nt", reason="Windows case aliases"))])
def test_guarded_writer_races(vault, mode, alias):
    ctx = mp.get_context("spawn")
    for name in ("x", "other"):
        assert call("brain_write", **(ARGS | {"path": f"wiki/{name}.md"})).startswith("Saved:")
    if mode != "create":
        assert call("brain_write", **ARGS).startswith("Saved:")
    before = snapshot(vault)
    mode_args = {"mode": "create" if mode == "create" else "replace"}
    if mode != "create":
        mode_args["expected_revision"] = revision(vault / PATH)
    tasks = []
    release = ctx.Event()
    for winning in (True, False):
        body = "Winner [[wiki/x]]" if winning else "Loser"
        args = ARGS | mode_args | {"body": body, "path": PATH if winning else alias}
        tool = "brain_write"
        if winning and mode == "append":
            tool, args = "brain_append", dict(path=PATH, section="Updates", content=body)
        if winning and mode == "patch":
            tool, args = "brain_patch", dict(path=PATH, anchor="Original", replacement=body)
        ready, start = ctx.Event(), ctx.Event()
        observed, obs_send = ctx.Pipe(duplex=False)
        result, res_send = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=child, args=(vault, args, ready, start, obs_send, release, res_send, winning, False, tool))
        tasks.append((proc, ready, start, observed, result))
    try:
        for proc, ready, *_ in tasks:
            proc.start()
            assert ready.wait(15), "child did not initialize"
        win, lose = tasks
        win[2].set()
        assert win[3].poll(10)
        stage, winning_bytes = win[3].recv()
        assert stage == "before-publish"
        lock_names = [p.name for p in (vault / ".index").glob("sb-write-*.lock")]
        assert len(lock_names) == 1
        lose[2].set()
        assert lose[3].poll(5) and lose[3].recv() == lock_names[0]
        assert not lose[4].poll(0) and snapshot(vault) == before
        release.set()
        prefix = {"append": "Appended", "patch": "Patched"}.get(mode, "Saved:")
        assert win[4].poll(10) and win[4].recv().startswith(prefix)
        conflict = "CREATE" if mode == "create" else "REVISION"
        assert lose[4].poll(10) and lose[4].recv().startswith(f"Error: WRITE_{conflict}_CONFLICT")
        for proc, *_ in tasks:
            proc.join(10)
            assert proc.exitcode == 0
        raw, stored, relations, vec, log = snapshot(vault)
        assert raw == winning_bytes and b"Winner [[wiki/x]]" in raw and b"Loser" not in raw
        assert server.parse_note(raw.decode())["body"] == stored["content"]
        assert [(r["from_name"], r["to_name"]) for r in relations] == [("wiki/sample", "wiki/x")]
        import struct
        expected = embedding([stored["title"] + chr(10) + stored["content"]], None)[0]
        assert struct.unpack(f"<{len(expected)}f", vec[0]) == tuple(expected)
        assert log.startswith(before[-1]) and log[len(before[-1]):].count(f"| {mode if mode in ('append', 'patch') else 'write'} | {PATH} |".encode()) == 1
        assert sum(item["path"].lower() == PATH for item in server._storage.list_notes()) == 1
    finally:
        release.set()
        for proc, *_ in tasks:
            if proc.pid is not None:
                if proc.is_alive():
                    proc.terminate()
                proc.join(5)


@pytest.mark.parametrize("metadata", ["attachment: !!binary YQ==", "scope: [beta]"])
def test_replace_rejects_non_indexable_metadata_before_publish(vault, metadata):
    assert call("brain_write", **ARGS).startswith("Saved:")
    note = vault / PATH
    raw = note.read_bytes()
    if metadata.startswith("scope:"):
        raw = raw.replace(b"scope: global", metadata.encode())
    else:
        raw = raw.replace(b"gist: Sample note", ("gist: Sample note" + chr(10) + metadata).encode())
    note.write_bytes(raw)
    before = snapshot(vault)
    try:
        result = call("brain_write", **(ARGS | {"mode": "replace", "expected_revision": revision(note), "body": "Replacement"}))
    except (TypeError, server.sqlite3.ProgrammingError) as exc:
        result = repr(exc)
    assert snapshot(vault) == before, result
    assert result.startswith("Error: non-indexable metadata"), result


def test_parallel_first_log_entries_survive(vault):
    ctx = mp.get_context("spawn")
    tasks = []
    release = ctx.Event()
    for first, path in [(True, PATH), (False, "wiki/other.md")]:
        ready, start = ctx.Event(), ctx.Event()
        observed, obs_send = ctx.Pipe(duplex=False)
        result, res_send = ctx.Pipe(duplex=False)
        child_args = (vault, ARGS | {"path": path}, ready, start, obs_send, release, res_send, first, True)
        tasks.append((ctx.Process(target=child, args=child_args), ready, start, observed, result, path))
    try:
        for proc, ready, *_ in tasks:
            proc.start()
            assert ready.wait(15)
        first, second = tasks
        first[2].set()
        assert first[3].poll(10) and first[3].recv() == "before-log"
        second[2].set()
        assert second[3].poll(10)
        event = second[3].recv()
        if event == "finished":  # Baseline: second writer logged before delayed initialization.
            assert b"| write | wiki/other.md |" in (vault / "log.md").read_bytes()
        else:
            assert event == write_lock._lock_path_for(vault, "log.md").name
        release.set()
        for proc, _, _, _, result, path in tasks:
            assert result.poll(10) and result.recv().startswith("Saved: " + path)
            proc.join(10)
            assert proc.exitcode == 0
            assert server._storage.get_note(path)["content"] == ARGS["body"]
        log = (vault / "log.md").read_bytes()
        assert log.count(b"# Vault Operation Log") == 1
        assert log.count(b"| write | wiki/sample.md |") == 1
        assert log.count(b"| write | wiki/other.md |") == 1
    finally:
        release.set()
        for proc, *_ in tasks:
            if proc.pid is not None:
                if proc.is_alive():
                    proc.terminate()
                proc.join(5)


def test_alias_reply_acknowledges_only_requested_note(vault):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to exercise the real OpenCode checkpoint")
    alias = "wiki/./sample.md"
    calls = [
        ("brain_write", ARGS),
        ("brain_append", {"section": "Updates", "content": "Appended"}),
        ("brain_patch", {"anchor": "Original", "replacement": "Patched"}),
    ]
    replies = [(tool, call(tool, **(args | {"path": alias}))) for tool, args in calls]
    assert [item["path"] for item in server._storage.list_notes() if item["path"].endswith("sample.md")] == [PATH]
    script = """
      import assert from 'node:assert/strict';
      import {createSaveCheckpoints} from './opencode/src/save-checkpoint.ts';
      const [path, replies] = JSON.parse(process.argv[1]);
      for (const [name, reply] of replies) {
        const tool = 'symbiosis-brain_' + name;
        for (const [text, accepted] of [[reply, true], [reply.replace('sample.md', 'other.md'), false]]) {
          const cp = createSaveCheckpoints();
          cp.onActivity('a', 1);
          cp.onTodo('a', [{status: 'in_progress'}]);
          cp.onBrainStart('a', 'call', tool, 1, path);
          cp.onTodo('a', [{status: 'completed'}]);
          cp.onBrainResult('a', 'call', tool, {content: [{type: 'text', text}]});
          const output = {title: 'Read', output: 'ORIGINAL', metadata: {}};
          cp.appendPending('a', 'read', output);
          assert.equal(output.output === 'ORIGINAL', accepted, JSON.stringify({name, text}));
        }
      }
    """
    result = subprocess.run([node, "--experimental-strip-types", "--input-type=module", "-e", script,
                             json.dumps([alias, replies])], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("stage", ["publish", "log", "note/index", "vector", "counter"])
def test_guarded_commit_failure_boundaries(vault, monkeypatch, stage):
    assert call("brain_write", **(ARGS | {"path": "wiki/x.md"})).startswith("Saved:")
    assert call("brain_write", **ARGS).startswith("Saved:")
    before = snapshot(vault)
    args = ARGS | dict(mode="replace", expected_revision=revision(vault / PATH), body="New [[wiki/x]]")
    def fail(*a, **kw):
        raise OSError("synthetic stage failure")
    if stage == "publish":
        def before_replace(src, dst):
            assert Path(src).is_file() and Path(dst) == vault / PATH
            fail()
        monkeypatch.setattr(os, "replace", before_replace)
    elif stage == "log":
        real_open = builtins.open
        def fail_log(path, *a, **kw):
            if path == vault / "log.md":
                fail()
            return real_open(path, *a, **kw)
        monkeypatch.setattr(builtins, "open", fail_log)
    elif stage == "note/index":
        monkeypatch.setattr(server._sync, "_sync_wikilinks", fail)
    elif stage == "vector":
        monkeypatch.setattr(server._search, "index_note", fail)
    else:
        monkeypatch.setattr(server, "_write_counter", fail)
    try:
        result = call("brain_write", **args)
    except OSError as exc:
        result = repr(exc)
    after = snapshot(vault)
    if stage == "publish":
        assert after == before
        assert sorted((vault / "wiki").iterdir()) == sorted([vault / PATH, vault / "wiki/x.md"])
        assert result.startswith("Error: WRITE_NOT_COMMITTED"), result
        return
    assert b"New [[wiki/x]]" in after[0] and after[1]["content"] == args["body"]
    assert (after[4] == before[4]) == (stage == "log")
    assert (after[2] == before[2]) == (stage == "note/index")
    assert (after[3] == before[3]) == (stage in ("note/index", "vector"))
    if stage == "counter":
        assert result.startswith("Saved:"), result
    else:
        assert result.startswith("Error: WRITE_COMMITTED_REPAIR_NEEDED"), result
        assert revision(vault / PATH) in result and PATH in result and stage in result
        assert "synthetic stage failure" not in result


def interrupt_after_publish(vault, args):
    write_lock.LOCK_DIR = vault / ".index"
    with patch.object(search, "_embed_documents", embedding):
        server._init(vault)
        with patch.object(server, "_append_log", lambda *_: os._exit(29)):
            call("brain_write", **args)


def test_interrupted_publication_has_no_success_response(vault):
    assert call("brain_write", **ARGS).startswith("Saved:")
    before = snapshot(vault)
    args = ARGS | dict(mode="replace", expected_revision=revision(vault / PATH), body="Interrupted")
    proc = mp.get_context("spawn").Process(target=interrupt_after_publish, args=(vault, args))
    proc.start()
    try:
        proc.join(15)
        assert proc.exitcode == 29
        after = snapshot(vault)
        assert b"Interrupted" in after[0] and after[0] != before[0]
        assert after[1:] == before[1:]
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(5)



@pytest.mark.parametrize('vector_fails', [False, True])
def test_lock_release_preserves_known_commit(vault, monkeypatch, vector_fails):
    assert call('brain_write', **(ARGS | {'path': 'wiki/x.md'})).startswith('Saved:')
    assert call('brain_write', **ARGS).startswith('Saved:')
    before = snapshot(vault)
    lock = write_lock._lock_path_for(vault, PATH)
    real_unlink = Path.unlink
    observed = []
    def unlink(path, *args, **kwargs):
        if path == lock:
            observed.append((vault / PATH).read_bytes())
            raise PermissionError('synthetic lock release failure')
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', unlink)
    if vector_fails:
        def fail(*_):
            raise OSError('synthetic vector failure')
        monkeypatch.setattr(server._search, 'index_note', fail)
    body = 'New [[wiki/x]]'
    try:
        result = call('brain_write', **(ARGS | dict(mode='replace', expected_revision=revision(vault / PATH), body=body)))
    except PermissionError as exc:
        result = repr(exc)
    after = snapshot(vault)
    assert observed == [after[0]] and after[0] != before[0] and lock.exists()
    assert after[0].endswith(body.encode() + bytes([10])) and after[1]['content'] == body
    assert after[2] == [{'from_name': 'wiki/sample', 'to_name': 'wiki/x', 'raw_target': 'wiki/x'}]
    assert (after[3] == before[3]) == vector_fails
    assert after[4].startswith(before[4]) and after[4][len(before[4]):].count(b'| write | wiki/sample.md |') == 1
    assert result.startswith('Error: WRITE_COMMITTED_REPAIR_NEEDED'), result
    assert f'revision={revision(vault / PATH)};' in result
    assert f'stages={"vector," if vector_fails else ""}lock-release.' in result


@pytest.mark.parametrize("tool,extra", [
    ("brain_append", dict(section="Updates", content="Added")),
    ("brain_patch", dict(anchor="Original", replacement="Revised")),
])
def test_incremental_mutation_rejects_unindexable_candidate(vault, tool, extra):
    assert call("brain_write", **ARGS).startswith("Saved:")
    note = vault / PATH
    note.write_bytes(note.read_bytes().replace(b"gist: Sample note", b"attachment: !!binary YQ==" + bytes([10]) + b"gist: Sample note"))
    before = snapshot(vault)
    result = call(tool, path=PATH, **extra)
    assert snapshot(vault) == before, result
    assert result.startswith("Error: non-indexable metadata"), result

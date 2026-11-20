from hashlib import sha256
from pathlib import Path

import pytest

import symbiosis_brain.server as server_mod


@pytest.fixture
async def initialized_server(tmp_vault_with_taxonomy: Path):
    """Initialize the module-level server state against a tmp vault."""
    server_mod._init(tmp_vault_with_taxonomy)
    yield server_mod
    if server_mod._storage is not None:
        server_mod._storage.close()
    server_mod._storage = None
    server_mod._search = None
    server_mod._sync = None
    server_mod._graph = None
    server_mod._temporal = None
    server_mod._vault_path = None
    server_mod._linter = None


async def _call(name: str, args: dict) -> str:
    result = await server_mod.call_tool(name, args)
    return result[0].text


@pytest.fixture
async def seeded_backlog(initialized_server, tmp_vault_with_taxonomy: Path):
    """Write a realistic backlog note via brain_write, return its path."""
    await _call("brain_write", {
        "path": "projects/sample-backlog.md",
        "title": "Sample Backlog",
        "body": "## Next Up\n\n- [[forward:Alpha]] task [[forward:Beta]]\n\n## Ideas\n\n- idea 1\n\n## Completed\n\n- done 1\n",
        "note_type": "project",
        "scope": "global",
        "gist": "sample backlog for append/patch tests",
    })
    return tmp_vault_with_taxonomy / "projects" / "sample-backlog.md"


class TestBrainAppend:
    async def test_appends_to_existing_section(self, seeded_backlog: Path):
        msg = await _call("brain_append", {
            "path": "projects/sample-backlog.md",
            "section": "Next Up",
            "content": "- extra item",
        })
        assert "Appended" in msg
        text = seeded_backlog.read_text(encoding="utf-8")
        assert "[[forward:Alpha]]" in text
        assert "- extra item" in text
        assert "- idea 1" in text
        assert "- done 1" in text

    async def test_missing_section_returns_error(self, seeded_backlog: Path):
        msg = await _call("brain_append", {
            "path": "projects/sample-backlog.md",
            "section": "Nonexistent",
            "content": "- x",
        })
        assert "Error" in msg
        assert "outline" in msg

    async def test_appends_to_h1_section(self, initialized_server, tmp_vault_with_taxonomy: Path):
        await _call("brain_write", {
            "path": "wiki/h1note.md",
            "title": "H1 Note",
            "body": "# Log\n\n- entry one\n",
            "note_type": "wiki",
            "scope": "global",
            "gist": "note with an h1 section",
        })
        msg = await _call("brain_append", {
            "path": "wiki/h1note.md",
            "section": "Log",
            "content": "- entry two",
        })
        assert "Appended" in msg
        text = (tmp_vault_with_taxonomy / "wiki" / "h1note.md").read_text(encoding="utf-8")
        assert "- entry one" in text
        assert "- entry two" in text

    async def test_create_if_missing(self, seeded_backlog: Path):
        msg = await _call("brain_append", {
            "path": "projects/sample-backlog.md",
            "section": "Parked",
            "content": "- parked item",
            "create_if_missing": True,
        })
        assert "Appended" in msg
        text = seeded_backlog.read_text(encoding="utf-8")
        assert "## Parked" in text
        assert "- parked item" in text

    async def test_path_outside_vault_rejected(self, initialized_server):
        msg = await _call("brain_append", {
            "path": "../outside.md",
            "section": "X",
            "content": "y",
        })
        assert "Error" in msg
        assert "vault" in msg.lower()

    async def test_note_not_found(self, initialized_server):
        msg = await _call("brain_append", {
            "path": "projects/does-not-exist.md",
            "section": "Next Up",
            "content": "x",
        })
        assert "Error" in msg
        assert "not found" in msg.lower()

    async def test_search_index_updated(self, seeded_backlog: Path):
        await _call("brain_append", {
            "path": "projects/sample-backlog.md",
            "section": "Next Up",
            "content": "- unique_marker_zxcv",
        })
        search_result = await _call("brain_search", {"query": "unique_marker_zxcv"})
        assert "unique_marker_zxcv" in search_result


class TestWriteCounter:
    """FR2: brain_write/append/patch append a `[counter] wrote=.. broken_added=.. orphans_now=..` line."""

    async def test_brain_write_counter_resolvable_links(
        self, initialized_server, tmp_vault_with_taxonomy: Path
    ):
        await _call("brain_write", {
            "path": "wiki/target.md", "title": "Target",
            "body": "# H\nbody only", "gist": "target note",
        })
        msg = await _call("brain_write", {
            "path": "wiki/referrer.md", "title": "Referrer",
            "body": "# H\nSee [[wiki/target]] and [[wiki/target]].", "gist": "referrer note",
        })
        assert msg.startswith("Saved:")  # legacy prefix preserved
        assert "wrote=1" in msg
        assert "broken_added=0" in msg
        assert "orphans_now=" in msg

    async def test_brain_write_forward_ref_counts_as_broken_added(self, initialized_server):
        msg = await _call("brain_write", {
            "path": "wiki/withfwd.md", "title": "Fwd",
            "body": "# H\n[[forward:wiki/not-yet]] and [[forward:wiki/also-not]]",
            "gist": "note with two forward refs",
        })
        assert msg.startswith("Saved:")
        assert "broken_added=2" in msg

    async def test_brain_append_counter_no_new_broken(self, seeded_backlog: Path):
        msg = await _call("brain_append", {
            "path": "projects/sample-backlog.md", "section": "Ideas",
            "content": "- plain idea, no links",
        })
        assert msg.startswith("Appended to")
        assert "broken_added=0" in msg

    async def test_brain_patch_removing_link_clamps_broken_added(self, seeded_backlog: Path):
        msg = await _call("brain_patch", {
            "path": "projects/sample-backlog.md",
            "anchor": "- [[forward:Alpha]] task [[forward:Beta]]",
            "replacement": "- no more forward refs",
        })
        assert msg.startswith("Patched")
        assert "broken_added=0" in msg  # delta clamped at 0, never negative

    async def test_brain_write_overwrite_removing_forward_ref_clamps(
        self, initialized_server, tmp_vault_with_taxonomy: Path
    ):
        await _call("brain_write", {
            "path": "wiki/target.md", "title": "T", "body": "# H\nbody", "gist": "g",
        })
        first = await _call("brain_write", {
            "path": "wiki/ref.md", "title": "R",
            "body": "# H\nSee [[wiki/target]] and [[forward:wiki/missing]]", "gist": "g",
        })
        assert "broken_added=1" in first
        # Overwrite removes the dangling forward-ref: delta = 0 - 1 = -1 -> clamp 0.
        second = await _call("brain_write", {
            "mode": "replace",
            "expected_revision": sha256((tmp_vault_with_taxonomy / "wiki/ref.md").read_bytes()).hexdigest(),
            "path": "wiki/ref.md", "title": "R",
            "body": "# H\nSee [[wiki/target]] and [[wiki/target]]", "gist": "g",
        })
        assert "broken_added=0" in second

    async def test_brain_write_new_note_satisfying_inbound_counts_zero(
        self, initialized_server
    ):
        # A forward-refs B; writing B clears A's broken inbound edge, but B's OWN
        # counter is per-source: B has no broken outgoing -> broken_added=0.
        await _call("brain_write", {
            "path": "wiki/aaa.md", "title": "A",
            "body": "# H\n[[forward:wiki/bbb]] [[forward:wiki/ccc]]", "gist": "g",
        })
        msg = await _call("brain_write", {
            "path": "wiki/bbb.md", "title": "B",
            "body": "# H\nplain body no links", "gist": "g",
        })
        assert "broken_added=0" in msg


class TestBrainPatch:
    async def test_replaces_unique_anchor(self, seeded_backlog: Path):
        msg = await _call("brain_patch", {
            "path": "projects/sample-backlog.md",
            "anchor": "[[forward:Alpha]] task",
            "replacement": "[[forward:Alpha]] task DONE",
        })
        assert "Patched" in msg
        text = seeded_backlog.read_text(encoding="utf-8")
        assert "[[forward:Alpha]] task DONE" in text
        assert "- idea 1" in text  # untouched

    async def test_anchor_not_found(self, seeded_backlog: Path):
        msg = await _call("brain_patch", {
            "path": "projects/sample-backlog.md",
            "anchor": "nonexistent_text_zzzz",
            "replacement": "x",
        })
        assert "Error" in msg
        assert "not found" in msg.lower()

    async def test_anchor_ambiguous(self, initialized_server, tmp_vault_with_taxonomy: Path):
        await _call("brain_write", {
            "path": "projects/dup.md",
            "title": "Dup",
            "body": "## Notes\n\nfoo\nfoo\n[[forward:A]] [[forward:B]]",
            "note_type": "project",
            "gist": "duplicate anchor test note",
        })
        msg = await _call("brain_patch", {
            "path": "projects/dup.md",
            "anchor": "foo",
            "replacement": "bar",
        })
        assert "Error" in msg
        assert "2" in msg or "multiple" in msg.lower() or "unique" in msg.lower()

    async def test_empty_replacement_deletes(self, seeded_backlog: Path):
        msg = await _call("brain_patch", {
            "path": "projects/sample-backlog.md",
            "anchor": "- idea 1\n",
            "replacement": "",
        })
        assert "Patched" in msg
        text = seeded_backlog.read_text(encoding="utf-8")
        assert "- idea 1" not in text
        assert "- done 1" in text  # untouched

    async def test_frontmatter_not_searched(self, initialized_server, tmp_vault_with_taxonomy: Path):
        await _call("brain_write", {
            "path": "projects/fm-guard.md",
            "title": "FM Guard",
            "body": "## Notes\n\nThe word test appears here.\n[[forward:A]] [[forward:B]]",
            "note_type": "project",
            "tags": ["test"],  # 'test' appears in frontmatter as a tag
            "gist": "frontmatter guard test note",
        })
        msg = await _call("brain_patch", {
            "path": "projects/fm-guard.md",
            "anchor": "test",
            "replacement": "TEST",
        })
        # Should find 'test' only in body, not in frontmatter tags → unique match OK
        assert "Patched" in msg
        raw = (tmp_vault_with_taxonomy / "projects" / "fm-guard.md").read_text(encoding="utf-8")
        # Tag should still be "test" in frontmatter; body word replaced to "TEST"
        assert "tags:\n- test" in raw or "tags: [test]" in raw or "- test" in raw.split("---")[1]
        body = raw.split("---", 2)[2]
        assert "TEST appears" in body

    async def test_path_outside_vault_rejected(self, initialized_server):
        msg = await _call("brain_patch", {
            "path": "../outside.md",
            "anchor": "x",
            "replacement": "y",
        })
        assert "Error" in msg
        assert "vault" in msg.lower()


class TestPatchGistGrandfathering:
    """B2: legacy-нота без gist патчится; битая ссылка при этом всё ещё блокируется."""

    async def test_patch_note_without_gist_adding_link_succeeds(
        self, initialized_server, tmp_vault_with_taxonomy: Path
    ):
        await _call("brain_write", {
            "path": "wiki/target.md", "title": "Target",
            "body": "# T\nplain body", "gist": "target note for patch tests",
        })
        legacy = tmp_vault_with_taxonomy / "reference" / "legacy.md"
        legacy.write_text(
            "---\ntitle: Legacy\ntype: wiki\nscope: global\n---\n\n"
            "## Notes\n\nplaceholder line\n",
            encoding="utf-8",
        )
        msg = await _call("brain_patch", {
            "path": "reference/legacy.md",
            "anchor": "placeholder line",
            "replacement": "see [[wiki/target]]",
        })
        assert msg.startswith("Patched"), msg
        assert "see [[wiki/target]]" in legacy.read_text(encoding="utf-8")

    async def test_patch_broken_link_still_hard_blocks(
        self, initialized_server, tmp_vault_with_taxonomy: Path
    ):
        legacy = tmp_vault_with_taxonomy / "reference" / "legacy2.md"
        legacy.write_text(
            "---\ntitle: Legacy Two\ntype: wiki\nscope: global\n---\n\n"
            "## Notes\n\nplaceholder line\n",
            encoding="utf-8",
        )
        msg = await _call("brain_patch", {
            "path": "reference/legacy2.md",
            "anchor": "placeholder line",
            "replacement": "see [[wiki/does-not-exist]]",
        })
        assert msg.startswith("Error"), msg
        assert "broken" in msg.lower()
        # Файл не переписан.
        assert "placeholder line" in legacy.read_text(encoding="utf-8")


@pytest.mark.parametrize("body,selector,chosen", [
    ("## # Example\nLiteral\n## Example\nBare", "# Example", b"Literal"),
    ("## Example\nBare", " \t## Example \t", b"Bare"),
    ("## # Example\nL1\n### # Example\nL2\n## Example\nBare", "# Example", None),
    ("## Example\nA\n### Example\nB", "# Example", None),
    ("## Example\nA", "example", None),
])
async def test_literal_first_selector(initialized_server, tmp_vault_with_taxonomy, body, selector, chosen):
    path = "wiki/select.md"
    assert (await _call("brain_write", dict(path=path, title="Select", body=body, gist="Choice"))).startswith("Saved:")
    note = tmp_vault_with_taxonomy / path
    before = note.read_bytes()
    reply = await _call("brain_append", dict(path=path, section=selector, content="NEW"))
    if chosen is None:
        assert reply.startswith("Error:"), reply
        assert note.read_bytes() == before
    else:
        assert reply.startswith("Appended"), reply
        assert chosen + b"\n\nNEW\n" in note.read_bytes()
        if b"Literal" in before:
            assert note.read_bytes().endswith(b"## Example\nBare\n")


@pytest.mark.parametrize("mode", ["offset", "section", "eof", "create", "stale", "fenced-offset", "wrong-offset",
                                  "open-eof", "open-final", "open-create", "fragment", "typo", "multiline",
                                  "blank", "bad-target", "conflicting", "eof-false", "revision-only", "missing-note"])
async def test_append_target_matrix(initialized_server, tmp_vault_with_taxonomy, mode):
    path = "wiki/target.md"
    source = (b"---\r\ntitle: Target # keep comment\r\ngist: Example\r\n"
              b"written_by: old # keep provenance comment\r\n---\r\n\r\n"
              + "Кириллица\r\n## Parent\r\nP\r\n### Child\nC\n## Same\r\none\r\n"
                "```\n## Ghost\n```\n### Same\ntwo".encode())
    if mode.startswith("open-"):
        source += b"\n~~~\n## Hidden"
    note = tmp_vault_with_taxonomy / path
    if mode != "missing-note":
        note.write_bytes(source)
        initialized_server._sync.sync_one(path)
    args = dict(path=path, content="NEW")
    digest = sha256(source).hexdigest()
    if mode in ("offset", "stale", "fenced-offset", "wrong-offset"):
        offset = source.index({"fenced-offset": b"## Ghost", "wrong-offset": b"two"}.get(mode, b"### Same"))
        args.update(heading_offset=offset, expected_revision="0" * 64 if mode == "stale" else digest)
    elif mode in ("eof", "open-eof", "eof-false"):
        args.update(target="eof")
        if mode == "eof-false":
            args.update(create_if_missing=False)
    elif mode in ("create", "open-create"):
        args.update(section=" ## Fresh ", create_if_missing=True)
    else:
        args.update(section={"open-final": "Same", "multiline": "Parent\n## Child", "blank": " \t",
                             "typo": "X" * 5000}.get(mode, "Parent"))
        if mode == "open-final":
            del args["section"]
            args.update(heading_offset=source.index(b"### Same"), expected_revision=digest)
        if mode == "fragment":
            args.update(content="```\nNEW")
        if mode == "bad-target":
            args.update(target="other")
        if mode == "conflicting":
            args.update(heading_offset=source.index(b"## Parent"), expected_revision=digest)
        if mode == "revision-only":
            args.update(expected_revision=digest)
    log = tmp_vault_with_taxonomy / "log.md"
    before_log = log.read_bytes() if log.exists() else None
    before_row = initialized_server._storage.get_note(path)
    reply = await _call("brain_append", args)
    if mode not in {"offset", "section", "eof", "create"}:
        assert reply.startswith("Error:"), reply
        assert len(reply) < 500
        assert (note.read_bytes() if note.exists() else None) == (source if mode != "missing-note" else None)
        assert (log.read_bytes() if log.exists() else None) == before_log
        assert initialized_server._storage.get_note(path) == before_row
        return
    assert reply.startswith("Appended to EOF in " if mode == "eof" else "Appended to "), reply
    updated = note.read_bytes()
    import re
    normalized = re.sub(rb"(?m)^written_by: .*? # keep provenance comment", b"written_by: old # keep provenance comment", updated)
    pos = source.index(b"### Child") if mode == "section" else len(source)
    assert normalized.startswith(source[:pos]) and normalized.endswith(source[pos:])
    fragment = normalized[pos:len(normalized) - len(source[pos:])]
    assert b"NEW" in fragment and b"\xe2\x80\x94" in fragment
    assert (b"## Fresh" in fragment) == (mode == "create")


@pytest.mark.parametrize("mode", ["fragment-four", "source-four", "fragment-three", "source-three", "child", "comment"])
async def test_append_review_boundaries(initialized_server, tmp_vault_with_taxonomy, mode):
    path = "wiki/review.md"
    head = b"---\ntitle: Note\ngist: Example\nwritten_by: >- # keep provenance comment\n  old\n---\n"
    if mode != "comment":
        head = head.replace(b">- # keep provenance comment\n  old", b"old")
    body = b"## Parent\nP\n  ### Child\nC\n## Next\nN\n" if mode == "child" else b"## Parent\nP\n## Next\nN\n"
    args = dict(path=path, section="Parent", content="NEW")
    if mode.startswith(("source-", "fragment-")):
        fence = "```\nNEW\n" + " " * (3 if mode.endswith("three") else 4) + "```"
        if mode.startswith("source-"):
            body += fence.encode() + b"\n"
            args = dict(path=path, target="eof", content="AFTER")
        else:
            args["content"] = fence
    note = tmp_vault_with_taxonomy / path
    raw = head + body
    note.write_bytes(raw)
    initialized_server._sync.sync_one(path)
    before = initialized_server._storage.get_note(path)
    log = tmp_vault_with_taxonomy / "log.md"
    reply = await _call("brain_append", args)
    if mode.endswith("four") or (mode == "comment" and reply.startswith("Error:")):
        assert reply.startswith("Error:"), reply
        assert note.read_bytes() == raw and not log.exists()
        assert initialized_server._storage.get_note(path) == before
        return
    assert reply.startswith("Appended"), reply
    updated = note.read_bytes()
    if mode == "comment":
        assert b" # keep provenance comment\n" in updated
        assert server_mod.frontmatter.loads(updated.decode()).metadata["written_by"] != "old"
    if mode == "child":
        from symbiosis_brain.sections import scan_headings
        sibling = b"  ### Child\nC\n## Next\nN\n"
        assert updated.endswith(sibling) and updated.index(b"NEW") < updated.index(sibling)
        parent, child, _ = scan_headings(raw, body_offset=len(head))
        assert parent.end_offset == child.heading_offset == raw.index(sibling)

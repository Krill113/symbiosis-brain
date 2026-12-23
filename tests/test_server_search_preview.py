"""Exercise the MCP renderer with real FTS5, without loading an embedding model."""

import pytest

from symbiosis_brain import server
from symbiosis_brain.search import SearchEngine
from symbiosis_brain.storage import Storage
from symbiosis_brain.temporal import TemporalManager


INTRO = "Обзор. " + "Материал для примера. " * 100


@pytest.fixture
def notes(db_path, monkeypatch):
    storage = Storage(db_path)
    monkeypatch.setattr(SearchEngine, "_try_load_vec", lambda self: False)
    monkeypatch.setattr(server, "_storage", storage)
    monkeypatch.setattr(server, "_search", SearchEngine(storage))
    monkeypatch.setattr(server, "_temporal", TemporalManager(storage))
    monkeypatch.setattr(server, "_ready", None)

    def add(body, path="a.md", scope="sample", title="Guide"):
        storage.upsert_note(path, title, body, "pattern", scope,
                            frontmatter={"gist": "Authored summary"})

    yield add
    storage.close()


async def search(query, mode="preview"):
    result = await server.call_tool("brain_search", {"query": query, "scope": "sample", "mode": mode})
    return result[0].text


@pytest.mark.asyncio
async def test_late_match_with_local_context_preserves_order_scope_and_gist(notes):
    notes(INTRO + "\n## Весна\nТолько в тени: саженцы поливать утром.")
    notes("Саженцы", "b.md", title="Саженцы")
    notes("Саженцы из другого проекта", "private.md", scope="other")
    preview = await search("саженцы")
    assert "## Весна\nТолько в тени: саженцы поливать утром." in preview
    assert "excerpt" in preview.lower() and "correction" in preview.lower()
    assert preview.index("b.md") < preview.index("a.md")
    assert "private.md" not in preview and "другого проекта" not in preview
    assert len(preview) < 650
    assert await search("саженцы", "gist") == (
        "[memory: 2 hits, scope=sample]\n- b.md — Authored summary\n- a.md — Authored summary"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", ["", INTRO], ids=["early", "late"])
async def test_late_correction_is_not_lost_behind_earlier_match(notes, lead):
    notes(lead + "\nСаженцы поливать утром.\n" + INTRO + "\nПоправка: только вечером.")
    preview = await search("саженцы")
    assert "Саженцы поливать утром." in preview
    assert "Поправка: только вечером." in preview
    assert len(preview) < 600


@pytest.mark.asyncio
async def test_clarification_heading_keeps_the_qualified_rule(notes):
    correction = '## Уточнение по поливу\n' + 'Общие условия. ' * 10 + 'В жару только вечером.'
    notes('Саженцы поливать утром.\n' + INTRO + '\n' + correction)
    preview = await search('саженцы')
    assert 'Саженцы поливать утром.' in preview
    assert 'В жару только вечером.' in preview
    assert len(preview) < 600


@pytest.mark.asyncio
async def test_multiple_amendments_do_not_privilege_an_unrelated_last_one(notes):
    notes('Саженцы: ' + 'вода ' * 60 + 'для теплицы.\n' + INTRO + '\n## Уточнение\nПервое.\n## Поправка\nЧужая тема.')
    preview = await search('саженцы')
    assert 'для теплицы.' in preview
    assert 'Чужая тема' not in preview
    assert 'corrections' in preview


@pytest.mark.asyncio
async def test_adjacent_correction_just_outside_the_old_prefix(notes):
    notes("текст " * 55 + "Саженцы поливать утром.\n" + "текст " * 30 + "\nПоправка: только вечером.")
    preview = await search("саженцы")
    assert "Саженцы поливать утром." in preview and "Поправка: только вечером." in preview


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["где это", "manual", "обзор"])
async def test_noise_title_only_and_early_hit_keep_original_preview(notes, query):
    notes(INTRO + "\nГде это?", title="Manual")
    assert await search(query) == "### Manual (a.md)\n\n" + INTRO[:500] + "..."


@pytest.mark.parametrize("change", ["replace", "delete", "unavailable"])
def test_preview_never_borrows_a_new_revision_or_fails_without_fts(notes, change):
    notes(INTRO + "\nСаженцы: первая версия.")
    storage = server._storage
    selected = storage.get_note("a.md")
    if change == "replace":
        notes(INTRO + "\nСаженцы: новая версия.")
    elif change == "delete":
        storage.delete_note("a.md")
    else:
        storage._conn.execute("DROP TABLE notes_fts")
    assert server._search_preview(selected, "саженцы") == INTRO[:500] + "..."

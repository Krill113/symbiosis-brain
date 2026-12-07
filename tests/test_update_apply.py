import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_update_inventory import HOOK, NEW, OLD, SKILL, binding, dump, manifest, put, runtime, snapshot


@pytest.fixture(autouse=True)
def stub_cli_for_nonexecutables(monkeypatch):
    # The inventory test installations are deliberately non-executable. The real
    # --version probe, including a missing entry module, is exercised by smoke.
    from symbiosis_brain.update import runner

    monkeypatch.setattr(runner, '_verify_cli', lambda *_: None, raising=False)


def first_hop(tmp_path, *, claude=False):
    from symbiosis_brain.update.inventory import ProfileRoots

    home = tmp_path / 'home'
    home.mkdir()
    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    put(vault / 'sentinel.md', b'synthetic vault untouched\n')
    config = home / '.claude.json' if claude else tmp_path / 'mcp.json'
    dump(config, {'mcpServers': {'symbiosis-brain': binding(python, vault)}})
    m = manifest(tmp_path)
    return m, ProfileRoots(home=home, mcp_configs=() if claude else (config,)), package


def fake_install(package, *, exit_code=0):
    # Emulate only the external package manager boundary; the coordinator will
    # independently re-read these files through the real inventory.
    old = package.parent / 'symbiosis_brain-0.7.4.dist-info'
    new = old.with_name('symbiosis_brain-0.7.5.dist-info')
    old.rename(new)
    put(new / 'METADATA', b'Name: symbiosis-brain\nVersion: 0.7.5\n')
    for key, raw in NEW.items():
        put(package / key, raw)
    return exit_code


def test_first_hop_builds_official_pip_command_updates_once_and_reverifies(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    calls = []

    def manager(command, env, cwd):
        calls.append(command)
        assert command[1:] == ('-I', '-m', 'pip', '--isolated', 'install', '--no-compile', '--index-url',
                               'https://pypi.org/simple', 'symbiosis-brain==0.7.5')
        assert 'PYTHONPATH' not in env and 'PIP_EXTRA_INDEX_URL' not in env
        assert Path(cwd).is_relative_to(roots.home)
        return fake_install(package)

    before = (tmp_path / 'mcp.json').read_bytes()
    result = update_existing(m, roots, manager=manager, locked=lambda *_: ())
    assert result.groups[0].state == 'installed'
    assert result.groups[0].clients[0].restart_required
    assert (tmp_path / 'mcp.json').read_bytes() == before
    result = update_existing(m, roots, manager=manager, locked=lambda *_: ())
    assert result.groups[0].state == 'no_change'
    assert len(calls) == 1


def test_preflight_blocks_package_before_skill_write_and_binds_approval(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    altered = put(package / SKILL, b'edited packaged skill\n')
    calls = []

    def manager(*_):
        calls.append(1)
        return fake_install(package)

    result = update_existing(m, roots, manager=manager, locked=lambda *_: ())
    blocked = result.groups[0]
    assert blocked.state == 'needs_action' and not calls
    approval, = blocked.approvals
    assert approval.path == altered
    assert approval.backup.read_bytes() == altered.read_bytes()
    put(altered, b'edit after requesting consent')
    result = update_existing(m, roots, (approval.id,), manager=manager, locked=lambda *_: ())
    assert result.groups[0].state == 'needs_action' and not calls
    new, = result.groups[0].approvals
    assert new.id != approval.id
    result = update_existing(m, roots, (new.id,), manager=manager, locked=lambda *_: ())
    assert result.groups[0].state == 'installed' and len(calls) == 1
    assert new.backup.read_bytes() == b'edit after requesting consent'


def test_locked_group_does_not_invoke_manager_and_independent_group_can_update(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    other, other_pkg = runtime(tmp_path / 'other')
    vault = tmp_path / 'vault'
    second = dump(tmp_path / 'other.json', {'mcpServers': {'symbiosis-brain': binding(other, vault)}})
    roots = replace(roots, mcp_configs=(*roots.mcp_configs, second))
    before = snapshot(package.parent.parent)

    def manager(cmd, *_):
        assert Path(cmd[0]) == other
        return fake_install(other_pkg)

    result = update_existing(m, roots, manager=manager,
                             locked=lambda target, *_: ('synthetic running server',) if target.package == package else ())
    assert {g.state for g in result.groups} == {'needs_action', 'installed'}
    assert snapshot(package.parent.parent) == before


def test_manager_error_after_replacement_is_not_reported_as_rollback_or_rerun(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    calls = []

    def manager(*_):
        calls.append(1)
        return fake_install(package, exit_code=1)

    first = update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    assert first.state == 'needs_action' and first.step == 'package'
    assert not first.clients[0].restart_required
    assert 'not automated' in first.recovery
    retry = update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    assert retry.state == 'needs_action' and len(calls) == 1


def test_foreign_file_created_during_install_is_not_overwritten(tmp_path):
    from symbiosis_brain.update.inventory import Source
    from symbiosis_brain.update.runner import update_existing
    from tests.test_update_inventory import digest

    m, roots, package = first_hop(tmp_path, claude=True)
    template = 'templates/claude-md-block.md'
    block = (Path(__file__).resolve().parents[1] / template).read_bytes().replace(b'\r\n', b'\n')
    m.sources[template] = Source(digest(block), digest(block))
    m.adapter_files['claude-code'] += (template,)
    put(package / template, block)
    target = roots.home / '.claude' / SKILL
    calls = []

    def manager(*_):
        calls.append(1)
        put(target, b'new unrelated file')
        return fake_install(package)

    first = update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    assert first.state == 'needs_action' and not first.clients[0].restart_required
    assert len(calls) == 1 and target.exists(), first
    assert target.read_bytes() == b'new unrelated file'
    assert not (roots.home / '.claude' / 'settings.json').exists()
    second = update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    assert second.step == 'recovery' and len(calls) == 1


def test_mixed_claude_hook_group_blocks_before_manager(tmp_path):
    from symbiosis_brain import install_lib
    from symbiosis_brain.update.inventory import Source
    from symbiosis_brain.update.runner import update_existing
    from tests.test_update_inventory import digest

    m, roots, package = first_hop(tmp_path, claude=True)
    template = 'templates/claude-md-block.md'
    block = (Path(__file__).resolve().parents[1] / template).read_bytes().replace(b'\r\n', b'\n')
    m.sources[template] = Source(digest(block), digest(block))
    m.adapter_files['claude-code'] += (template,)
    put(package / template, block)
    profile = roots.home / '.claude'
    mixed = install_lib._hooks_block('~/.claude/hooks')['Stop'][0]
    mixed['hooks'].append({'type': 'command', 'command': 'my-foreign-hook'})
    dump(profile / 'settings.json', {'hooks': {'Stop': [mixed]}})
    before = (snapshot(profile), snapshot(package))
    calls = []

    def manager(*_):
        calls.append(True)
        return fake_install(package)

    out = update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    assert out.state == 'needs_action' and out.step == 'preflight' and not calls
    assert 'Stop' in out.detail[0]
    assert (snapshot(profile), snapshot(package)) == before


def test_pending_journal_survives_lost_package_metadata(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    calls = []

    def manager(*_):
        calls.append(True)
        (package.parent / 'symbiosis_brain-0.7.4.dist-info/METADATA').unlink()
        return 1

    result = update_existing(m, roots, manager=manager, locked=lambda *_: ())
    assert result.groups[0].step == 'package'
    result = update_existing(m, roots, manager=manager, locked=lambda *_: ())
    blocked = result.groups[0]
    assert blocked.step == 'recovery' and len(calls) == 1
    journals = list((roots.home / '.symbiosis-brain-update').glob('*.json'))
    assert len(journals) == 1 and str(journals[0]) in blocked.recovery


def test_shared_codex_opencode_skill_blocks_only_its_group(tmp_path):
    from symbiosis_brain.update.runner import update_existing
    from tests.test_update_inventory import codex, node_path, opencode

    m, roots, package = first_hop(tmp_path)
    oc_python, oc_package = runtime(tmp_path / 'oc-runtime')
    cx_python, _ = runtime(tmp_path / 'cx-runtime')
    vault = tmp_path / 'vault'
    shared = roots.home / '.agents/skills'
    put(shared / SKILL.removeprefix('skills/'), b'foreign shared skill')
    cx = codex(tmp_path / 'codex', binding(cx_python, vault))
    oc, _ = opencode(tmp_path / 'oc', oc_python, oc_package, vault, shared)
    roots = replace(roots, codex=(cx,), opencode=(oc,), node=node_path())
    before = tuple(snapshot(p) for p in (shared, cx, oc.parent, cx_python.parent.parent, oc_python.parent.parent))
    calls = []

    def manager(cmd, *_):
        calls.append(Path(cmd[0]))
        assert calls == [tmp_path / 'runtime' / cx_python.parent.name / cx_python.name]
        return fake_install(package)

    result = update_existing(m, roots, manager=manager, locked=lambda *_: ())
    blocked = next(g for g in result.groups if {c.adapter for c in g.clients} == {'codex', 'opencode'})
    installed = next(g for g in result.groups if {c.adapter for c in g.clients} == {'mcp'})
    assert blocked.state == 'needs_action' and any('skill-collision' in v for v in blocked.detail)
    assert installed.state == 'installed' and len(calls) == 1
    assert before == tuple(snapshot(p) for p in (shared, cx, oc.parent, cx_python.parent.parent, oc_python.parent.parent))


def test_claude_repairs_missing_hook_without_onboarding_or_rebinding(tmp_path):
    from symbiosis_brain import install_lib
    from symbiosis_brain.update.inventory import Source
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path, claude=True)
    profile = roots.home / '.claude'
    registration = (roots.home / '.claude.json').read_bytes()
    template = 'templates/claude-md-block.md'
    raw_block = (Path(__file__).resolve().parents[1] / template).read_bytes().replace(b'\r\n', b'\n')
    from tests.test_update_inventory import digest
    m.sources[template] = Source(digest(raw_block), digest(raw_block))
    m.adapter_files['claude-code'] += (template,)
    put(package / template, raw_block)
    put(profile / 'CLAUDE.md', b'Unrelated instructions.\n\n' + raw_block)
    expected_hooks = install_lib._hooks_block('~/.claude/hooks')
    stop = [expected_hooks['Stop'][0], {'hooks': [{'type': 'command', 'command': 'foreign-hook'}]}]
    settings = dump(profile / 'settings.json', {'unrelated': {'setting': True}, 'hooks': {'Stop': stop}})
    vault_before = snapshot(tmp_path / 'vault')
    result = update_existing(m, roots, manager=lambda *_: fake_install(package), locked=lambda *_: ())
    assert result.groups[0].state == 'installed', result.groups[0]
    assert (profile / HOOK).read_bytes() == OLD[HOOK]
    assert (profile / SKILL).read_bytes() == NEW[SKILL]
    after = json.loads(settings.read_bytes())
    assert after['unrelated'] == {'setting': True}
    assert after['hooks'] == {**expected_hooks, 'Stop': stop}
    assert (roots.home / '.claude.json').read_bytes() == registration
    assert snapshot(tmp_path / 'vault') == vault_before

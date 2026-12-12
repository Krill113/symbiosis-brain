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


@pytest.mark.parametrize('scenario', ['stock', 'package-only', 'edited', 'newer', 'wrong-receipt', 'raced'])
def test_opencode_076_repair(tmp_path, monkeypatch, scenario):
    from symbiosis_brain.update import runner
    from symbiosis_brain.update.inventory import ProfileRoots, Source
    from tests.test_update_inventory import digest, node_path, opencode

    node = node_path()
    if node is None:
        pytest.skip('Node is needed for JSONC inventory')
    home = tmp_path / 'home'
    home.mkdir()
    vault = tmp_path / 'vault'
    vault.mkdir()
    profile = tmp_path / 'profile'
    python, package = runtime(tmp_path / 'runtime', '0.7.5')
    config, state = opencode(profile, python, package, vault, package / 'other-skills')
    unrelated = put(profile / 'plugins' / 'unrelated.ts', b'export default {}\n')
    receipt_path = state / 'receipt.json'
    receipt = json.loads(receipt_path.read_bytes())
    owner = 'symbiosis-brain-opencode-v1'
    # Exercise the parent array owned by a fresh install with no prior plugin key.
    server = receipt['operations'][1]
    server.update(path=['plugin'], afterValue=[server['afterValue']])
    del server['ownershipId']
    tui = profile / 'tui.json'
    tui_tuple = [str(package / 'opencode/tui.tsx'), {'adapterId': owner, 'enabled': True}]
    dump(tui, {'plugin': [tui_tuple]})
    receipt['operations'].append({'kind': 'json', 'target': str(tui), 'path': ['plugin', 0],
                                  'ownershipId': owner + ':tui', 'afterValue': tui_tuple})
    receipt['targetManifest'].append(str(tui))
    for name in ('brain-init', 'brain-save', 'brain-sync'):
        body = 'synthetic command\n'
        path = put(profile / 'command' / (name + '.md'), body.encode())
        receipt['operations'].append({'kind': 'file', 'target': str(path), 'after': body})
        receipt['targetManifest'].append(str(path))
    payload = {'opencode/' + name: (b'old ' + name.encode(), b'new ' + name.encode())
               for name in ('server.ts', 'tui.tsx')}
    for path, (old, _) in payload.items():
        put(package / path, old)
    receipt['artifacts'] = {key + suffix: value for key, path in
                            [('server', 'opencode/server.ts'), ('tui', 'opencode/tui.tsx')]
                            for suffix, value in [('Path', str(package / path)), ('Sha256', digest(payload[path][0]))]}
    dump(receipt_path, receipt)
    m = manifest(tmp_path)
    m = replace(m, starting_version='0.7.5', target='0.7.6',
                sources={**m.sources, **{p: Source(digest(old), digest(new)) for p, (old, new) in payload.items()}},
                adapter_files={**m.adapter_files, 'opencode': (SKILL, *payload)})
    roots = ProfileRoots(home=home, opencode=(profile,), node=node)
    calls = []

    def install_package(version='0.7.6'):
        old = package.parent / 'symbiosis_brain-0.7.5.dist-info'
        info = old.with_name(f'symbiosis_brain-{version}.dist-info')
        old.rename(info)
        put(info / 'METADATA', f'Name: symbiosis-brain\nVersion: {version}\n'.encode())
        for path, data in NEW.items():
            put(package / path, data)
        for path, (_, new) in payload.items():
            put(package / path, new)

    def manager(*_):
        calls.append('package')
        install_package()
        if scenario == 'raced':
            put(config, config.read_bytes() + b'\n// Concurrent change\n')
        return 0

    def repair(command, **kwargs):
        from subprocess import CompletedProcess

        calls.append('repair')
        assert command[0:3] == [str(python), '-I', '-c']
        assert command[4:] == ['setup', 'opencode', '--repair', '--config-dir', str(config),
                               '--vault', str(vault), '--node', str(node)]
        assert Path(kwargs['cwd']) != profile and kwargs['env']['HOME'] != str(home)
        assert kwargs['env']['SYMBIOSIS_BRAIN_OPENCODE_RELEASE_REPAIR'] == '1'
        registered = str(package / 'opencode')
        put(config, config.read_bytes().replace(json.dumps(str(package / 'opencode/server.ts')).encode(),
                                                json.dumps(registered).encode()))
        tui_tuple[0] = registered
        dump(tui, {'plugin': [tui_tuple]})
        server['afterValue'][0][0] = registered
        receipt['artifacts'].update(serverSha256=digest(payload['opencode/server.ts'][1]),
                                    tuiSha256=digest(payload['opencode/tui.tsx'][1]))
        dump(receipt_path, receipt)
        return CompletedProcess(command, 0, stdout=b'', stderr=b'')

    original_run = runner.subprocess.run
    monkeypatch.setattr(runner.subprocess, 'run', lambda command, **kw:
                        repair(command, **kw) if 'setup' in command else original_run(command, **kw))
    if scenario in {'package-only', 'newer'}:
        install_package('0.7.7' if scenario == 'newer' else '0.7.6')
    elif scenario == 'edited':
        put(config, config.read_bytes().replace(b'"enabled": true', b'"enabled": false', 1))
    elif scenario == 'wrong-receipt':
        receipt['artifacts']['serverSha256'] = 'f' * 64
        dump(receipt_path, receipt)
    before = snapshot(profile)
    result = runner.update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    if scenario in {'edited', 'newer', 'wrong-receipt', 'raced'}:
        assert result.state == 'needs_action'
        assert calls == (['package'] if scenario == 'raced' else [])
        if scenario != 'raced':
            assert snapshot(profile) == before
    else:
        assert result.state == 'installed', result.detail
        assert result.clients[0].restart_required
        assert calls == (['package', 'repair'] if scenario == 'stock' else ['repair'])
        assert unrelated.read_bytes() == b'export default {}\n'
        after = snapshot(profile)
        again = runner.update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
        assert again.state == 'no_change'
        assert snapshot(profile) == after
        assert calls.count('repair') == 1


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

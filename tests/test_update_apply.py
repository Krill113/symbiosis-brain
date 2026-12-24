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


@pytest.mark.parametrize('scenario', ['stock', 'package-only', 'edited', 'newer', 'wrong-receipt', 'raced', 'directory-077'])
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
    if scenario == 'directory-077':
        registered = str(package / 'opencode')
        put(config, config.read_bytes().replace(json.dumps(str(package / 'opencode/server.ts')).encode(),
                                                json.dumps(registered).encode()))
        server['afterValue'][0][0] = registered
        tui_tuple[0] = registered
        dump(tui, {'plugin': [tui_tuple]})
        dump(receipt_path, receipt)
        m = replace(m, starting_version='0.7.7', target='0.7.8',
                    sources={**m.sources, **{p: Source(digest(old), digest(old)) for p, (old, _) in payload.items()}})
        info = package.parent / 'symbiosis_brain-0.7.5.dist-info'
        renamed = info.with_name('symbiosis_brain-0.7.7.dist-info')
        info.rename(renamed)
        put(renamed / 'METADATA', b'Name: symbiosis-brain\nVersion: 0.7.7\n')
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

    def manager(command, *_):
        calls.append('package')
        if scenario == 'directory-077':
            assert command[-1] == 'symbiosis-brain==0.7.8'
            return fake_install(package, start='0.7.7', target='0.7.8')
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
        assert calls == {'stock': ['package', 'repair'], 'directory-077': ['package']}.get(scenario, ['repair'])
        if scenario == 'directory-077':
            assert snapshot(profile) == before
        assert unrelated.read_bytes() == b'export default {}\n'
        after = snapshot(profile)
        again = runner.update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
        assert again.state == 'no_change'
        assert snapshot(profile) == after
        assert calls.count('repair') == (0 if scenario == 'directory-077' else 1)


@pytest.mark.parametrize('scenario', ['stock', 'target-only', 'bad-hash', 'premature', 'bad-tui', 'missing-command',
                                     'parallel-command', 'alternate-config', 'alternate-tui', 'duplicate-plugin',
                                     'stale-config', 'stale-receipt', 'stale-interpreter', 'wrong-payload',
                                     'unsafe-env', 'locked', 'missing-lock', 'wrong-receipt-target', 'non-json-receipt'])
def test_opencode_081_managed_receipt_refresh(tmp_path, monkeypatch, scenario):
    from symbiosis_brain.update import inventory, runner
    from symbiosis_brain.update.inventory import ProfileRoots, Source
    from tests.test_update_inventory import digest, node_path, opencode

    node = node_path()
    if node is None:
        pytest.skip('Node is needed for JSONC inventory')
    vault = (tmp_path / 'vault'); vault.mkdir()
    home = (tmp_path / 'home'); home.mkdir()
    profile = home / '.config/opencode'
    python, package = runtime(tmp_path / 'runtime', '0.8.0')
    config, state = opencode(profile, python, package, vault, package / 'other-skills')
    receipt_path = state / 'receipt.json'
    receipt = json.loads(receipt_path.read_bytes())
    receipt['installedAt'] = '2026-01-01T00:00:00Z'
    if scenario != 'missing-lock':
        put(state / 'lock', b'\x00')
    cfg = json.loads(config.read_text(encoding='utf-8').split('\n', 1)[1])
    cfg['plugin'][0][0] = str(package / 'opencode')
    cfg['plugin'].append('external-plugin')
    cfg['mcp']['external'] = {'type': 'remote', 'url': 'https://example.invalid'}
    cfg['mcp']['symbiosis-brain'].update(timeout=1234, environment={'EXTERNAL_OPTION': 'keep'})
    if scenario == 'unsafe-env':
        cfg['mcp']['symbiosis-brain']['environment']['PythonPath'] = 'outside'
    if scenario == 'duplicate-plugin':
        cfg['plugin'].append(str(package / 'opencode'))
    put(config, ('// external settings and comment survive\n' + json.dumps(cfg)).encode())
    receipt['operations'][0]['afterValue'] = cfg['mcp']['symbiosis-brain']
    receipt['operations'][1] = {'kind': 'json', 'target': str(config), 'path': ['plugin'],
                                'afterValue': [cfg['plugin'][0]]}
    tui = profile / 'tui.json'
    owner = 'symbiosis-brain-opencode-v1'
    tui_tuple = [str(package / 'opencode'), {'adapterId': owner, 'enabled': True}]
    dump(tui, {'plugin': ['external-tui', tui_tuple], 'theme': 'custom'})
    receipt['operations'].append({'kind': 'json', 'target': str(tui), 'path': ['plugin', 1],
                                  'ownershipId': owner + ':tui', 'afterValue': tui_tuple})
    for name in ('brain-init', 'brain-save', 'brain-sync'):
        body = 'synthetic command\n'
        path = profile / 'command' / (name + '.md')
        if scenario != 'missing-command' or name != 'brain-save':
            put(path, body.encode())
        receipt['operations'].append({'kind': 'file', 'target': str(path), 'after': body})
    receipt['targetManifest'] = list(dict.fromkeys(op['target'] for op in receipt['operations']))
    if scenario == 'wrong-receipt-target':
        receipt['targetManifest'].append(str(tmp_path / 'outside.json'))
    if scenario == 'non-json-receipt':
        receipt['operations'][0]['beforeValue'] = float('nan')
    server, tui_module = 'opencode/server.ts', 'opencode/tui.tsx'
    payload = {server: (b'old server', b'new server'), tui_module: (b'same tui', b'same tui')}
    for path, (old, _) in payload.items():
        put(package / path, old)
    receipt['artifacts'] = {'serverPath': str(package / server), 'serverSha256': digest(payload[server][0]),
                            'tuiPath': str(package / tui_module), 'tuiSha256': digest(payload[tui_module][0])}
    if scenario in {'bad-hash', 'premature'}:
        receipt['artifacts']['serverSha256'] = 'f' * 64 if scenario == 'bad-hash' else digest(payload[server][1])
    if scenario == 'bad-tui':
        receipt['artifacts']['tuiSha256'] = 'f' * 64
    if scenario == 'parallel-command':
        put(profile / 'commands/brain-save.md', b'external command')
    if scenario == 'alternate-config':
        dump(profile / 'opencode.json', {})
    if scenario == 'alternate-tui':
        dump(profile / 'tui.jsonc', {})
    dump(receipt_path, receipt)
    base = manifest(tmp_path)
    m = replace(base, starting_version='0.8.0', target='0.8.1',
                sources=base.sources | {p: Source(digest(old), digest(new)) for p, (old, new) in payload.items()},
                adapter_files=base.adapter_files | {'opencode': (SKILL, *payload)})
    monkeypatch.setattr(inventory, 'bundled_manifest', lambda: m)
    roots = ProfileRoots(home=home, opencode=(config,), node=node)
    calls = []

    def install():
        fake_install(package, start='0.8.0', target='0.8.1')
        put(package / server, b'unexpected server' if scenario == 'wrong-payload' else payload[server][1])

    def manager(command, *_):
        assert command[-1] == 'symbiosis-brain==0.8.1'
        calls.append(command)
        install()
        if scenario == 'stale-config':
            put(config, config.read_bytes() + b'\n// Concurrent change\n')
        if scenario == 'stale-receipt':
            put(receipt_path, receipt_path.read_bytes() + b'\n')
        if scenario == 'stale-interpreter':
            put(python, b'changed interpreter')
        return 0

    if scenario == 'target-only':
        install()
    before = snapshot(profile)
    before_runtime = snapshot(python.parent.parent)
    apply = lambda: runner.update_existing(m, roots, manager=manager, locked=lambda *_: ()).groups[0]
    if scenario == 'locked':
        with runner._lease(state, name='lock'):
            result = apply()
    else:
        result = apply()
    after = snapshot(profile)
    if scenario not in {'stock', 'target-only'}:
        assert result.state == 'needs_action', result.detail
        assert not any(client.restart_required for client in result.clients)
        journals = list((home / '.symbiosis-brain-update').glob('*.json'))
        if scenario in {'stale-config', 'stale-receipt', 'stale-interpreter', 'wrong-payload'}:
            assert len(calls) == 1 and result.recovery and len(journals) == 1
            assert json.loads(receipt_path.read_bytes()) == receipt
            changed = {'stale-config': {'opencode.jsonc'}, 'stale-receipt': {'.symbiosis-brain-install/receipt.json'}}
            assert {p for p in before if before[p] != after[p]} == changed.get(scenario, set())
        else:
            assert not calls and not journals
            assert after == before and snapshot(python.parent.parent) == before_runtime
        return
    assert result.state == 'installed', result.detail
    assert result.clients[0].restart_required
    expected = receipt | {'artifacts': receipt['artifacts'] | {'serverSha256': digest(payload[server][1])}}
    assert json.loads(receipt_path.read_bytes()) == expected
    assert {p for p in before if before[p] != after[p]} == {'.symbiosis-brain-install/receipt.json'}
    assert set(before) == set(after)
    assert apply().state == 'no_change'
    assert snapshot(profile) == after
    assert len(calls) == (1 if scenario == 'stock' else 0)


@pytest.mark.parametrize('scenario', ['flat', 'nested', 'nested-isolated', 'nested-disabled', 'nested-conflict', 'old-peer',
                                     'unverified-peer', 'manager-failure', 'compatible-peers', 'same-runtime'])
def test_081_vault_peer_preflight(tmp_path, scenario):
    from symbiosis_brain.update import runner
    from symbiosis_brain.update.inventory import ProfileRoots

    home = tmp_path / 'home'; home.mkdir()
    vault = tmp_path / 'shared-vault'; vault.mkdir()
    other = tmp_path / 'independent-vault'; other.mkdir()
    runtime_a, pkg_a = runtime(tmp_path / 'a', '0.8.0')
    runtime_b, pkg_b = runtime(tmp_path / 'b', '0.7.10' if scenario == 'old-peer' else '0.8.0')
    runtime_c, pkg_c = runtime(tmp_path / 'c', '0.8.0')
    config = dump(tmp_path / 'first.json', {'mcpServers': {'symbiosis-brain': binding(runtime_a, vault)}})
    independent = dump(tmp_path / 'independent.json', {'mcpServers': {'symbiosis-brain': binding(runtime_c, other)}})
    peer_mcp, peer_oc = (), ()
    if scenario.startswith(('flat', 'nested')):
        spec = {'type': 'local', 'command': [str(runtime_b), '-c',
                'from symbiosis_brain.install_cli import main; main()', 'serve', '--vault', str(vault)]}
        if scenario == 'flat':
            spec['enabled'] = True
        else:
            spec.update(disabled=scenario != 'nested', timeout={'startup': 900}, pool=True, codemode=False)
            if scenario == 'nested-conflict':
                spec['enabled'] = True
        if scenario == 'nested-isolated':
            spec['disabled'] = False
            spec['command'].insert(1, '-I')
        mcp = {'manual-brain' if scenario == 'nested-isolated' else 'symbiosis-brain': spec}
        peer = dump(home / '.config/opencode/opencode.json', {'mcp': mcp if scenario == 'flat' else {'servers': mcp}})
        peer_oc = (peer,)
        original = snapshot(peer.parent)
    else:
        spec = binding(runtime_a if scenario == 'same-runtime' else runtime_b, vault)
        if scenario == 'unverified-peer':
            spec['command'] = 'symbiosis-brain'
        peer_mcp = (dump(tmp_path / 'peer.json', {'mcpServers': {'symbiosis-brain': spec}}),)
    roots = ProfileRoots(home=home, mcp_configs=(config, *peer_mcp, independent), opencode=peer_oc)
    m = replace(manifest(tmp_path), starting_version='0.8.0', target='0.8.1')
    calls = []

    def manager(command, *_):
        pkg = {str(r): p for r, p in ((runtime_a, pkg_a), (runtime_b, pkg_b), (runtime_c, pkg_c))}[command[0]]
        calls.append(pkg)
        return fake_install(pkg, start='0.8.0', target='0.8.1',
                            exit_code=7 if scenario == 'manager-failure' and pkg != pkg_c
                            and sum(p != pkg_c for p in calls) == 2 else 0)

    report = runner.update_existing(m, roots, manager=manager, locked=lambda *_: ())
    independent_result = next(g for g in report.groups if any(c.binding == independent for c in g.clients))
    shared = [g for g in report.groups if g is not independent_result]
    assert independent_result.state == 'installed'
    if scenario in {'compatible-peers', 'same-runtime', 'manager-failure'}:
        assert len(shared) == 1 and len(shared[0].clients) == 2
        assert sorted(calls) == sorted([pkg_a, pkg_c] if scenario == 'same-runtime' else [pkg_a, pkg_b, pkg_c])
        if scenario == 'manager-failure':
            assert shared[0].state == 'needs_action' and shared[0].recovery
            assert not any(c.restart_required for c in shared[0].clients)
            calls.clear()
            again = runner.update_existing(m, roots, manager=manager, locked=lambda *_: ())
            assert {g.state for g in again.groups} == {'needs_action', 'no_change'}
            assert not calls
        else:
            assert shared[0].state == 'installed' and all(c.restart_required for c in shared[0].clients)
    else:
        assert calls == [pkg_c]
        assert len(shared) == 1 and shared[0].state == 'needs_action' and len(shared[0].clients) == 2
    if peer_oc:
        assert any('unmanaged' in d.lower() for d in shared[0].detail)
        assert snapshot(peer.parent) == original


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


def fake_install(package, *, exit_code=0, start='0.7.4', target='0.7.5'):
    # Emulate only the external package manager boundary; the coordinator will
    # independently re-read these files through the real inventory.
    old = package.parent / f'symbiosis_brain-{start}.dist-info'
    new = old.with_name(f'symbiosis_brain-{target}.dist-info')
    old.rename(new)
    put(new / 'METADATA', f'Name: symbiosis-brain\nVersion: {target}\n'.encode())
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


def test_approval_is_required_even_when_release_skill_template_did_not_change(tmp_path):
    from symbiosis_brain.update.inventory import Source
    from symbiosis_brain.update.runner import update_existing
    from tests.test_update_inventory import digest

    m, roots, package = first_hop(tmp_path)
    stock = digest(NEW[SKILL])
    m.sources[SKILL] = Source(stock, stock)
    altered = put(package / SKILL, b'local edit\n')
    r = update_existing(m, roots, manager=lambda *_: pytest.fail('must ask first'), locked=lambda *_: ()).groups[0]
    approval, = r.approvals
    assert approval.path == altered and approval.backup.read_bytes() == b'local edit\n'
    r = update_existing(m, roots, (approval.id,), manager=lambda *_: fake_install(package), locked=lambda *_: ()).groups[0]
    assert r.state == 'installed', r.detail
    assert altered.read_bytes() == NEW[SKILL]


def test_crlf_historical_skill_is_replaced_without_approval(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    skill = put(package / SKILL, OLD[SKILL].replace(b'\n', b'\r\n'))
    assert skill.read_bytes() != OLD[SKILL]
    r = update_existing(m, roots, manager=lambda *_: fake_install(package), locked=lambda *_: ()).groups[0]
    assert r.state == 'installed', r.detail
    assert skill.read_bytes() == NEW[SKILL]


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


def test_late_lock_after_independent_update_refuses_without_pending_journal(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    other, other_pkg = runtime(tmp_path / 'other')
    config = dump(tmp_path / 'other.json', {'mcpServers': {
        'symbiosis-brain': binding(other, tmp_path / 'vault')}})
    roots = replace(roots, mcp_configs=(*roots.mcp_configs, config))
    before = snapshot(other.parent.parent)
    calls = []

    def locked(target, *_):
        return ('late external lock',) if calls and target.package == other_pkg else ()

    def manager(cmd, *_):
        calls.append(Path(cmd[0]))
        return 1 if calls[-1] == other else fake_install(package)

    result = update_existing(m, roots, manager=manager, locked=locked)
    assert [g.state for g in result.groups] == ['installed', 'needs_action']
    refusal = result.groups[1]
    assert refusal.step == 'close-before-rerun' and 'late external lock' in refusal.detail
    assert len(calls) == 1 and calls[0] != other
    assert not list((roots.home / '.symbiosis-brain-update').glob('*.json'))
    assert snapshot(other.parent.parent) == before

    result = update_existing(m, roots, manager=lambda *_: fake_install(other_pkg), locked=lambda *_: ())
    assert [g.state for g in result.groups] == ['no_change', 'installed']


def test_preflight_sees_later_group_and_combines_lock_with_approval(tmp_path):
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path)
    other, other_pkg = runtime(tmp_path / 'other')
    put(other_pkg / SKILL, b'edited packaged skill\n')
    second = dump(tmp_path / 'other.json', {'mcpServers': {
        'symbiosis-brain': binding(other, tmp_path / 'vault')}})
    roots = replace(roots, mcp_configs=(*roots.mcp_configs, second))
    checked = set()

    def locked(target, *_):
        checked.add(target.package)
        return ('synthetic external lock',) if target.package == other_pkg else ()

    def manager(*_):
        assert checked == {package, other_pkg}
        return fake_install(package)

    result = update_existing(m, roots, manager=manager, locked=locked)
    assert {g.state for g in result.groups} == {'installed', 'needs_action'}
    blocked = next(g for g in result.groups if g.state == 'needs_action')
    assert blocked.approvals[0].path == other_pkg / SKILL
    assert 'synthetic external lock' in blocked.detail


@pytest.mark.parametrize('pinned', [False, True])
def test_uv_command_constrains_target_without_creating_a_new_pin(tmp_path, pinned):
    from symbiosis_brain.update.inventory import inspect_existing
    from symbiosis_brain.update.runner import _command

    m, roots, _ = first_hop(tmp_path)
    target = inspect_existing(m, roots).groups[0].runtimes[0]
    target = replace(target, layout='uv-tool', pinned=pinned)
    uv = put(tmp_path / 'uv.exe', b'synthetic executable')
    cmd = _command(target, '0.7.7', uv)
    assert cmd[-1] == 'symbiosis-brain==0.7.7'
    assert cmd[2:4] == (('tool', 'install') if pinned else ('pip', 'install'))
    if not pinned:
        assert cmd[cmd.index('--python') + 1] == str(target.python)
    assert cmd[cmd.index('--default-index') + 1] == 'https://pypi.org/simple'
    assert '--no-config' in cmd
    assert '--no-sources' in cmd


@pytest.mark.parametrize('available', [False, True])
def test_unpinned_uv_checks_target_before_writing_pending_journal(tmp_path, available):
    from symbiosis_brain.update.inventory import ProfileRoots
    from symbiosis_brain.update.runner import update_existing

    tools, bin_dir = tmp_path / 'tools', tmp_path / 'bin'
    python, package = runtime(tools / 'symbiosis-brain')
    put(package.parent / 'symbiosis_brain-0.7.4.dist-info/INSTALLER', b'uv\n')
    shim = bin_dir / Path(binding(python, tmp_path)['command']).name
    put(python.parent.parent / 'uv-receipt.toml', (
        '[tool]\nrequirements = [{name="symbiosis-brain"}]\n'
        f'entrypoints = [{{ name="symbiosis-brain", install-path={json.dumps(str(shim))} }}]\n'
    ).encode())
    vault = tmp_path / 'vault'
    vault.mkdir()
    config = dump(tmp_path / 'mcp.json', {'mcpServers': {'symbiosis-brain': binding(python, vault)}})
    home = tmp_path / 'home'
    home.mkdir()
    roots = ProfileRoots(home=home, mcp_configs=(config,), uv_tool_dir=tools, uv_tool_bin_dir=bin_dir)
    uv = tmp_path / 'uv.exe'
    uv.touch()
    calls = []

    def manager(command, _, state):
        calls.append(command)
        if '--dry-run' in command:
            assert not list(state.glob('*.json'))
            return 0 if available else 1
        assert list(state.glob('*.json'))
        return fake_install(package) if available else 1

    result = update_existing(manifest(tmp_path), roots, uv=uv, manager=manager, locked=lambda *_: ()).groups[0]
    if available:
        assert result.state == 'installed'
        probe, install = calls
        assert probe == (*install, '--dry-run')
    else:
        assert result.state == 'needs_action'
        assert '0.7.5' in result.detail[0] and '0.7.4 was not changed' in result.detail[0]
        assert len(calls) == 1 and '--dry-run' in calls[0]
        assert (package.parent / 'symbiosis_brain-0.7.4.dist-info').is_dir()
        assert not list((home / '.symbiosis-brain-update').glob('*.json'))


def test_update_ignores_unchanged_custom_global_instructions(tmp_path):
    import os

    from symbiosis_brain import install_lib
    from symbiosis_brain.update.inventory import Source
    from symbiosis_brain.update.runner import update_existing
    from tests.test_update_inventory import digest

    m, roots, package = first_hop(tmp_path, claude=True)
    profile = roots.home / '.claude'
    template = 'templates/claude-md-block.md'
    raw_block = (Path(__file__).resolve().parents[1] / template).read_bytes().replace(b'\r\n', b'\n')
    m.sources[template] = Source(digest(raw_block), digest(raw_block))
    m.adapter_files['claude-code'] += (template,)
    put(package / template, raw_block)
    instructions = put(profile / 'CLAUDE.md', b'Custom global rules only.\r\n')
    settings = dump(profile / 'settings.json', {
        'env': {'SYMBIOSIS_BRAIN_VAULT': str(tmp_path / 'vault'),
                'SYMBIOSIS_BRAIN_TOOLS': str(package),
                'SYMBIOSIS_BRAIN_PYTHON': str(tmp_path / 'runtime' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))},
        'permissions': {'allow': install_lib.SB_PERMISSIONS},
        'statusLine': {'type': 'command', 'command': 'bash ~/.claude/hooks/sb-statusline.sh', 'refreshInterval': 23},
        'hooks': install_lib._hooks_block('~/.claude/hooks')})
    before = instructions.read_bytes(), settings.read_bytes()
    result = update_existing(m, roots, manager=lambda *_: fake_install(package), locked=lambda *_: ())
    assert result.groups[0].state == 'installed', result.groups[0]
    assert (instructions.read_bytes(), settings.read_bytes()) == before
    result = update_existing(m, roots, manager=lambda *_: pytest.fail('manager reran'), locked=lambda *_: ())
    assert result.groups[0].state == 'no_change', result.groups[0]


@pytest.mark.parametrize('defect', [None, 'tools', 'path', 'hooks'])
def test_bare_claude_updates_only_proven_hook_runtime(tmp_path, defect):
    import os
    from zipfile import ZipFile

    from symbiosis_brain import install_lib
    from symbiosis_brain.update.runner import update_existing

    m, roots, package = first_hop(tmp_path, claude=True)
    bindir = tmp_path / 'runtime' / ('Scripts' if os.name == 'nt' else 'bin')
    python = bindir / ('python.exe' if os.name == 'nt' else 'python')
    launcher = bindir / ('symbiosis-brain.exe' if os.name == 'nt' else 'symbiosis-brain')
    script = b'#!' + os.fsencode(python) + b'\nfrom symbiosis_brain.entry_cli import main\n'
    if os.name == 'nt':
        put(launcher, b'MZ')
        with ZipFile(launcher, 'a') as z:
            z.writestr('__main__.py', script)
    else:
        put(launcher, script)
    profile = roots.home / '.claude'
    vault = tmp_path / 'vault'
    reg = {'command': 'symbiosis-brain', 'args': ['serve', '--vault', str(vault)]}
    if defect == 'path':
        reg['env'] = {'Path': str(tmp_path / 'other')}
    registry = dump(roots.home / '.claude.json', {'mcpServers': {'symbiosis-brain': reg}})
    settings = dump(profile / 'settings.json', {
        'env': {'SYMBIOSIS_BRAIN_PYTHON': str(python), 'SYMBIOSIS_BRAIN_VAULT': str(vault),
                'SYMBIOSIS_BRAIN_TOOLS': str(tmp_path / 'other' if defect == 'tools' else package)},
        'hooks': {} if defect == 'hooks' else install_lib._hooks_block('~/.claude/hooks'),
        'permissions': {'allow': install_lib.SB_PERMISSIONS},
        'statusLine': {'type': 'command', 'command': 'bash ~/.claude/hooks/sb-statusline.sh'}})
    before = registry.read_bytes(), settings.read_bytes()
    result = update_existing(m, roots, manager=lambda *_: fake_install(package), locked=lambda *_: ()).groups[0]
    assert (registry.read_bytes(), settings.read_bytes()) == before
    if defect is None:
        assert result.state == 'installed', result.detail
        assert result.clients[0].restart_required
        assert any('MCP runtime not confirmed' in note for note in result.detail)
    else:
        assert result.state == 'needs_action'
        assert (package.parent / 'symbiosis_brain-0.7.4.dist-info').is_dir()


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

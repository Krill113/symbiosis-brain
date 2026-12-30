import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SKILL = 'skills/brain-init/SKILL.md'
HOOK = 'hooks/brain-session-start.sh'
CODEX = 'templates/codex/hooks.json'
OLD = {SKILL: b'old canonical skill\n', HOOK: b'old hook\n', CODEX: (REPO / CODEX).read_bytes()}
NEW = {**OLD, SKILL: b'new canonical skill\n', CODEX: OLD[CODEX].replace(b'\r\n', b'\n')}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def dump(path, data):
    return put(path, json.dumps(data).encode())


def manifest(tmp_path):
    from symbiosis_brain.update.inventory import load_manifest

    data = {
        'schema': 1, 'target': '0.7.5', 'starting_version': '0.7.4',
        'guide_url': 'https://github.com/Krill113/symbiosis-brain/blob/v0.7.5/docs/updating-brain.md',
        'layouts': ['uv-tool', 'pip-venv'], 'migrations': [],
        'old_wheel_sha256': '0' * 64,
        'sources': {p: {'old': digest(OLD[p]), 'target': digest(NEW[p])} for p in OLD},
        'adapters': {
            'claude-code': {'files': [SKILL, HOOK], 'verify': ['binding', 'claude-settings']},
            'opencode': {'files': [SKILL], 'verify': ['binding', 'opencode-receipt']},
            'codex': {'files': [SKILL, CODEX], 'verify': ['binding', 'codex-hooks']},
            'mcp': {'files': [], 'verify': ['binding']},
        },
    }
    return load_manifest(dump(tmp_path / 'fixture-manifest.json', data))


def runtime(root, version='0.7.4'):
    # The executable fixture contains no usable code; inspection must never run it.
    python = put(root / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'), b'not executable')
    home = root.parent / 'base'
    home.mkdir(exist_ok=True)
    put(home / ('python.exe' if os.name == 'nt' else 'python3.13'), b'not executable')
    put(root / 'pyvenv.cfg', f'home = {home}\ninclude-system-site-packages = false\nversion = 3.13.12\n'.encode())
    site = root / ('Lib/site-packages' if os.name == 'nt' else 'lib/python3.13/site-packages')
    info = site / f'symbiosis_brain-{version}.dist-info'
    put(info / 'METADATA', f'Name: symbiosis-brain\nVersion: {version}\n'.encode())
    put(info / 'INSTALLER', b'pip\n')
    put(site / 'pip-25.0.dist-info/METADATA', b'Name: pip\nVersion: 25.0\n')
    package = site / 'symbiosis_brain'
    for path, content in OLD.items():
        put(package / path, content)
    return python, package


def binding(python, vault):
    name = 'symbiosis-brain' + ('.exe' if os.name == 'nt' else '')
    executable = python.with_name(name)
    if not executable.exists():
        stub = f'#!{python}\nfrom symbiosis_brain.entry_cli import main\n'.encode()
        if os.name == 'nt':
            put(executable, b'MZ...' + f'#!{python}\n'.encode())
            with zipfile.ZipFile(executable, 'a') as z:
                z.writestr('__main__.py', stub)
        else:
            put(executable, stub)
    return {'command': str(executable), 'args': ['serve', '--vault', str(vault)]}


def codex(root, registration):
    r = registration
    text = f'[mcp_servers.symbiosis-brain]\ncommand = {json.dumps(r["command"])}\nargs = {json.dumps(r["args"])}\n'
    put(root / 'config.toml', text.encode())
    dump(root / 'hooks.json', {'hooks': {}})
    return root


def opencode(root, python, package, vault, skills):
    cfg = {'mcp': {'symbiosis-brain': {'type': 'local', 'enabled': True, 'command': [str(python), '-c',
           'from symbiosis_brain.install_cli import main; main()', 'serve', '--vault', str(vault)]}},
           'skills': {'paths': [str(package / 'skills'), str(skills)]},
           'plugin': [[str(package / 'opencode/server.ts'), {'adapterId': 'symbiosis-brain-opencode-v1',
                       'enabled': True, 'python': str(python), 'tools': str(package), 'vault': str(vault)}]]}
    target = put(root / 'opencode.jsonc', ('// owned profile\n' + json.dumps(cfg)).encode())
    state = root / '.symbiosis-brain-install'
    operations = [
        {'kind': 'json', 'target': str(target), 'path': k, 'afterValue': v,
         'ownershipId': 'symbiosis-brain-opencode-v1:' + owner}
        for k, v, owner in [(['mcp', 'symbiosis-brain'], cfg['mcp']['symbiosis-brain'], 'mcp'),
                            (['plugin', 0], cfg['plugin'][0], 'server'),
                            (['skills', 'paths', 0], str(package / 'skills'), 'skills')]
    ]
    dump(state / 'receipt.json', {'schema': 1, 'transactionId': 'test', 'root': str(root),
         'pythonExe': str(python), 'packageDir': str(package), 'journal': str(state / 'journal.json'),
         'operations': operations, 'targetManifest': [str(target)]})
    return target, state


def inspect(tmp_path, **roots):
    from symbiosis_brain.update.inventory import ProfileRoots, inspect_existing

    return inspect_existing(manifest(tmp_path), ProfileRoots(home=tmp_path / 'home', **roots))


def snapshot(root):
    return {p.relative_to(root).as_posix(): ('link', os.readlink(p)) if p.is_symlink() or p.is_junction() else
            p.read_bytes() if p.is_file() else ('dir',) for p in root.rglob('*')}


def codes(issues):
    return {issue.code for issue in issues}


def node_path():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node required to execute the shipped JSONC parser')
    return Path(node)


def test_shared_runtime_and_resource_groups(tmp_path):
    first, _ = runtime(tmp_path / 'one')
    second, package = runtime(tmp_path / 'two')
    third, _ = runtime(tmp_path / 'three')
    vault = tmp_path / 'vault'
    other = tmp_path / 'other-vault'
    vault.mkdir()
    other.mkdir()
    c1 = codex(tmp_path / 'inactive', binding(first, vault))
    unrelated = dump(tmp_path / 'unrelated.json', {'mcpServers': {'symbiosis-brain': binding(third, vault)}})
    shared = tmp_path / 'home/.agents/skills'
    put(shared / 'brain-init/SKILL.md', b'user-owned skill')
    oc, _ = opencode(tmp_path / 'custom', second, package, other, shared)
    generic = dump(tmp_path / 'mcp.json', {'mcpServers': {'symbiosis-brain': binding(first, other)}})
    roots = dict(codex=(c1,), opencode=(oc,), mcp_configs=(generic, unrelated), node=node_path())
    result = inspect(tmp_path, **roots)
    grouped = next(g for g in result.groups if len(g.runtimes) == 2)
    assert {r.prefix for r in grouped.runtimes} == {first.parent.parent, second.parent.parent}
    assert {c.adapter for c in grouped.connections} == {'codex', 'opencode', 'mcp'}
    assert {'skill-collision', 'duplicate-skill'} <= codes(grouped.blockers)
    independent = next(g for g in result.groups if g is not grouped)
    # The MCP-only profile shares a vault but no runtime or mutable resource.
    assert independent.runtimes[0].prefix == third.parent.parent


def test_bare_host_command_does_not_use_updater_path(tmp_path, monkeypatch):
    first, _ = runtime(tmp_path / 'one')
    second, _ = runtime(tmp_path / 'two')
    vault = tmp_path / 'vault'
    vault.mkdir()
    reg = binding(first, vault)
    another = binding(second, vault)
    monkeypatch.setenv('PATH', str(first.parent) + os.pathsep + str(second.parent))
    cfg = dump(tmp_path / 'home/.claude.json', {'mcpServers': {'symbiosis-brain': {
        **reg, 'command': 'symbiosis-brain'}}})
    result = inspect(tmp_path)
    assert 'host-executable-unverified' in codes(result.groups[0].blockers)
    assert result.groups[0].connections[0].executable is None
    result = inspect(tmp_path, host_executables={cfg: Path(another['command'])})
    assert result.groups[0].runtimes[0].prefix == second.parent.parent


def test_edited_package_and_legacy_copy_not_owned_by_equality(tmp_path):
    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    home = tmp_path / 'home'
    dump(home / '.claude.json', {'mcpServers': {'symbiosis-brain': binding(python, vault)}})
    put(package / SKILL, b'local edit')
    copied = put(home / '.claude' / SKILL, b'local edit')
    put(home / '.claude' / HOOK, OLD[HOOK])
    manifest(tmp_path)
    before = snapshot(tmp_path)
    result = inspect(tmp_path)
    assert snapshot(tmp_path) == before
    group, = result.groups
    assert {'packaged-skill-modified', 'skill-collision'} <= codes(group.blockers)
    assert next(r for r in group.resources if r.path == copied).state == 'collision'
    assert next(r for r in group.resources if r.path == package / SKILL).state == 'modified'


def test_opencode_pending_journal_inspection_is_read_only(tmp_path):
    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    config, state = opencode(tmp_path / 'custom', python, package, vault, tmp_path / 'nonexistent')
    put(package / 'opencode/install/main.mjs', b'throw new Error("must not execute discovered code")')
    dump(state / 'journal.json', {'phase': 'applying'})
    manifest(tmp_path)
    before = snapshot(tmp_path)
    result = inspect(tmp_path, opencode=(config,), node=node_path())
    assert snapshot(tmp_path) == before
    group, = result.groups
    assert 'opencode-recovery-required' in codes(group.blockers)
    assert group.connections[0].vault == vault
    assert group.runtimes[0].prefix == python.parent.parent


def test_foreign_and_dangling_links_are_not_overwrite_candidates(tmp_path):
    python, _ = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    dump(tmp_path / 'home/.claude.json', {'mcpServers': {'symbiosis-brain': binding(python, vault)}})
    link = tmp_path / 'home/.claude' / SKILL
    link.parent.mkdir(parents=True)
    foreign = put(tmp_path / 'foreign.md', OLD[SKILL])
    try:
        link.symlink_to(foreign)
    except OSError as exc:
        if os.name != 'nt':
            pytest.skip(f'symlink unavailable: {exc}')
        # Junction creation does not require SeCreateSymbolicLinkPrivilege.
        link.parent.rmdir()
        foreign_dir = tmp_path / 'foreign-dir'
        foreign = put(foreign_dir / 'SKILL.md', OLD[SKILL])
        env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
        cmd = Path(env['SystemRoot']) / 'System32/cmd.exe'
        result = subprocess.run([str(cmd), '/d', '/c', 'mklink', '/J', str(link.parent), str(foreign_dir)],
                                cwd=tmp_path, env=env, capture_output=True)
        assert result.returncode == 0, result.stderr
    manifest(tmp_path)
    for _ in range(2):
        before = snapshot(tmp_path)
        group, = inspect(tmp_path).groups
        assert 'unsafe-resource-link' in codes(group.blockers)
        assert snapshot(tmp_path) == before
        if foreign.exists():
            foreign.unlink()


def test_uv_receipt_proves_default_index_and_records_pin(tmp_path):
    tool_root, bin_dir = tmp_path / 'tools', tmp_path / 'bin'
    python, package = runtime(tool_root / 'symbiosis-brain')
    vault = tmp_path / 'vault'
    vault.mkdir()
    entry = Path(binding(python, vault)['command'])
    shim = bin_dir / entry.name
    shim.parent.mkdir()
    if os.name == 'nt':
        # uv stores its shebang in the ZIP member; pip/distlib places it before the ZIP.
        put(entry, b'MZ...')
        with zipfile.ZipFile(entry, 'a', compression=zipfile.ZIP_STORED) as z:
            z.writestr('__main__.py', f'#!{python}\nfrom symbiosis_brain.entry_cli import main\n')
        shutil.copyfile(entry, shim)
    else:
        shim.symlink_to(entry)
    put(package.parent / 'symbiosis_brain-0.7.4.dist-info/INSTALLER', b'uv\n')
    receipt = python.parent.parent / 'uv-receipt.toml'
    cfg = ('[tool]\nrequirements = [{name="symbiosis-brain", specifier="==0.7.4"}]\n'
           f'entrypoints = [{{ name="symbiosis-brain", from="symbiosis-brain", install-path={json.dumps(str(shim))} }}]\n'
           '[tool.options]\nindex = [{url="https://pypi.org/simple", explicit=false, default=true, format="simple", authenticate="auto"}]\n')
    put(receipt, cfg.encode())
    config = dump(tmp_path / 'existing.json', {'mcpServers': {'symbiosis-brain': {'command': str(shim),
                  'args': ['serve', '--vault', str(vault)]}}})
    roots = dict(mcp_configs=(config,), uv_tool_dir=tool_root, uv_tool_bin_dir=bin_dir)
    group, = inspect(tmp_path, **roots).groups
    assert group.runtimes[0].layout == 'uv-tool'
    assert group.runtimes[0].pinned
    assert 'uv-pin-needs-decision' in codes(group.blockers)
    put(receipt, cfg.replace('pypi.org', 'example.invalid').encode())
    group, = inspect(tmp_path, **roots).groups
    assert not group.runtimes and 'binding-unverified' in codes(group.blockers)


def test_plain_python_is_not_a_brain_console(tmp_path):
    python, _ = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    cfg = dump(tmp_path / 'mcp.json', {'mcpServers': {'symbiosis-brain': {
        'command': str(python), 'args': ['serve', '--vault', str(vault)]}}})
    group, = inspect(tmp_path, mcp_configs=(cfg,)).groups
    assert not group.runtimes and 'binding-unverified' in codes(group.blockers)


def test_malformed_opencode_receipt_blocks_without_crashing(tmp_path):
    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    config, state = opencode(tmp_path / 'custom', python, package, vault, tmp_path / 'nonexistent')
    receipt = state / 'receipt.json'
    data = json.loads(receipt.read_bytes())
    data['operations'].append(None)
    dump(receipt, data)
    manifest(tmp_path)
    before = snapshot(tmp_path)
    group, = inspect(tmp_path, opencode=(config,), node=node_path()).groups
    assert 'opencode-ownership-unverified' in codes(group.blockers)
    assert snapshot(tmp_path) == before


def test_unchanged_profile_override_is_preserved_in_ownership_plan(tmp_path):
    python, _ = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    dump(tmp_path / 'home/.claude.json', {'mcpServers': {'symbiosis-brain': binding(python, vault)}})
    override = put(tmp_path / 'home/.claude' / SKILL, b'local override')
    m = manifest(tmp_path)
    m.sources[SKILL] = type(m.sources[SKILL])(digest(OLD[SKILL]), digest(OLD[SKILL]))
    from symbiosis_brain.update.inventory import ProfileRoots, inspect_existing
    group, = inspect_existing(m, ProfileRoots(home=tmp_path / 'home')).groups
    assert not group.blockers
    assert next(r for r in group.resources if r.path == override).state == 'preserve-override'


def test_owned_opencode_alias_and_modified_command_remain_attributed(tmp_path):
    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    config, state = opencode(tmp_path / 'custom', python, package, vault, tmp_path / 'nonexistent')
    text = config.read_text(encoding='utf-8').replace('"symbiosis-brain":', '"brain":')
    put(config, text.encode())
    receipt_path = state / 'receipt.json'
    receipt = json.loads(receipt_path.read_bytes())
    receipt['operations'][0]['path'][-1] = 'brain'
    dest = put(config.parent / 'command/brain-init.md', b'Original command.\n')
    receipt['operations'].append({'kind': 'file', 'target': str(dest), 'before': None,
                                  'after': 'Original command.\n', 'progress': 'done'})
    receipt['targetManifest'].append(str(dest))
    dump(receipt_path, receipt)
    roots = dict(opencode=(config,), node=node_path())
    group, = inspect(tmp_path, **roots).groups
    assert group.connections[0].name == 'brain'
    assert group.runtimes[0].prefix == python.parent.parent
    assert 'opencode-command-collision' not in codes(group.blockers)
    put(dest, b'User changed this command.\n')
    group, = inspect(tmp_path, **roots).groups
    assert 'opencode-command-collision' in codes(group.blockers)
    assert dest.read_bytes() == b'User changed this command.\n'


def test_codex_owned_hook_is_distinct_from_foreign_or_modified_entry(tmp_path):
    from symbiosis_brain.adapters.codex.manual import render_hooks

    python, _ = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    r = binding(python, vault)
    profile = codex(tmp_path / 'codex-home', r)
    hooks = render_hooks(Path(r['command']), vault)
    hooks['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': 'foreign command'}]})
    path = dump(profile / 'hooks.json', hooks)
    manifest(tmp_path)
    before = snapshot(tmp_path)
    group, = inspect(tmp_path, codex=(profile,)).groups
    assert snapshot(tmp_path) == before
    assert next(resource for resource in group.resources if resource.path == path).state == 'owned'
    hooks['hooks']['Stop'][0]['hooks'][0]['timeout'] = 1
    dump(path, hooks)
    group, = inspect(tmp_path, codex=(profile,)).groups
    assert 'codex-hook-collision' in codes(group.blockers)


def test_default_and_explicit_opencode_profiles_share_a_group(tmp_path):
    first, first_package = runtime(tmp_path / 'one')
    second, second_package = runtime(tmp_path / 'two')
    vault = tmp_path / 'vault'
    vault.mkdir()
    shared = tmp_path / 'shared-skills'
    put(shared / SKILL.removeprefix('skills/'), b'local skill')
    default, _ = opencode(tmp_path / 'home/.config/opencode', first, first_package, vault, shared)
    custom, _ = opencode(tmp_path / 'custom', second, second_package, vault, shared)
    group, = inspect(tmp_path, opencode=(custom,), node=node_path()).groups
    assert {c.source for c in group.connections} == {default, custom}
    assert len(group.runtimes) == 2
    assert 'skill-collision' in codes(group.blockers)


def test_codex_missing_skill_blocks_without_proven_root(tmp_path):
    python, _ = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    profile = codex(tmp_path / 'codex-home', binding(python, vault))
    group, = inspect(tmp_path, codex=(profile,)).groups
    assert 'codex-skill-layout-unverified' in codes(group.blockers)
    assert {r.path for r in group.resources if r.state == 'missing' and r.source == SKILL} == {
        profile / SKILL, tmp_path / 'home/.agents' / SKILL}


@pytest.mark.parametrize('canonical', [True, False])
def test_codex_missing_support_file_uses_proven_skill_root(tmp_path, canonical):
    from symbiosis_brain.update.inventory import ProfileRoots, Source, inspect_existing

    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    profile = codex(tmp_path / 'codex-home', binding(python, vault))
    shared = tmp_path / 'home/.agents'
    put(shared / SKILL, OLD[SKILL] if canonical else b'locally written marker')
    reference = 'skills/brain-init/references/guide.md'
    put(package / reference, b'canonical')
    m = manifest(tmp_path)
    m.sources[reference] = Source(digest(b'canonical'), digest(b'canonical'))
    m.adapter_files['codex'] += (reference,)
    group, = inspect_existing(m, ProfileRoots(home=tmp_path / 'home', codex=(profile,))).groups
    assert ('codex-skill-layout-unverified' in codes(group.blockers)) == (not canonical)
    expected = {shared / reference} if canonical else {shared / reference, profile / reference}
    assert {r.path for r in group.resources if r.state == 'missing' and r.source == reference} == expected


def test_serve_without_vault_argument_does_not_establish_binding(tmp_path):
    python, _ = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    reg = {**binding(python, vault), 'args': ['serve'], 'env': {'SYMBIOSIS_BRAIN_VAULT': str(vault)}}
    source = dump(tmp_path / 'mcp.json', {'mcpServers': {'symbiosis-brain': reg}})
    group, = inspect(tmp_path, mcp_configs=(source,)).groups
    assert 'binding-unverified' in codes(group.blockers)
    assert group.connections[0].vault is None


def test_newer_neighbor_is_read_only_and_shared_skill_must_be_compatible(tmp_path):
    from symbiosis_brain.adapters.codex.manual import render_hooks

    old, _ = runtime(tmp_path / 'old')
    newer, package = runtime(tmp_path / 'newer', '0.7.10')
    put(package / SKILL, NEW[SKILL])
    vault = tmp_path / 'vault'
    vault.mkdir()
    old_profile = codex(tmp_path / 'old-profile', binding(old, vault))
    new_reg = binding(newer, vault)
    new_profile = codex(tmp_path / 'new-profile', new_reg)
    dump(new_profile / 'hooks.json', render_hooks(Path(new_reg['command']), vault))
    shared = put(tmp_path / 'home/.agents' / SKILL, NEW[SKILL])
    roots = dict(codex=(old_profile, new_profile))
    group, = inspect(tmp_path, **roots).groups
    assert not group.blockers
    assert {c.runtime.version: c.disposition for c in group.connections} == {'0.7.4': 'update', '0.7.10': 'no-write'}
    put(shared, OLD[SKILL])
    group, = inspect(tmp_path, **roots).groups
    assert 'newer-compatibility-unverified' in codes(group.blockers)
    assert next(c for c in group.connections if c.runtime.version == '0.7.10').disposition == 'blocked'
    assert shared.read_bytes() == OLD[SKILL]


@pytest.mark.parametrize('defect', [None, 'stale-file', 'missing-file', 'missing-setting', 'duplicate-hook',
                                    'marker-only', 'wrong-binding', 'managed-override', 'clean-project',
                                    'registered-project-override', 'user-binding-project-override',
                                    'registered-project-traversal'])
def test_newer_claude_requires_verified_visible_components(tmp_path, defect):
    from symbiosis_brain import install_lib
    from symbiosis_brain.install_cli import SB_PERMISSIONS
    from symbiosis_brain.update.inventory import ProfileRoots, Source, inspect_existing

    python, package = runtime(tmp_path / 'runtime', '0.7.10')
    home = tmp_path / 'home'
    profile = home / '.claude'
    vault = tmp_path / 'vault'
    vault.mkdir()
    reg = binding(python, vault)
    entries = {'symbiosis-brain': reg}
    registry = {'mcpServers': entries}
    if defect in {'clean-project', 'registered-project-override', 'user-binding-project-override',
                  'registered-project-traversal'}:
        project = tmp_path / 'project'
        overlay = project / '.claude/settings.local.json'
        if defect == 'clean-project':
            dump(overlay, {'unrelated': True})
            dump(tmp_path / 'unrelated/.claude/settings.local.json', {'disableAllHooks': True})
        elif defect != 'registered-project-traversal':
            dump(overlay, {'disableAllHooks': True})
        key = (project / '..' / 'unrelated').as_posix() if defect == 'registered-project-traversal' else project.as_posix()
        registry['projects'] = {key: {}}
        if defect != 'user-binding-project-override':
            registry.pop('mcpServers')
            registry['projects'][key]['mcpServers'] = entries
        if defect == 'clean-project':
            registry['projects'][(tmp_path / 'unrelated').as_posix()] = {}
    dump(home / '.claude.json', registry)
    m = manifest(tmp_path)
    template = 'templates/claude-md-block.md'
    block = (REPO / template).read_bytes().replace(b'\r\n', b'\n')
    statusline = 'hooks/sb-statusline.sh'
    command = 'commands/brain-sync.md'
    payload = {SKILL: NEW[SKILL], HOOK: NEW[HOOK], statusline: b'canonical statusline', command: b'canonical command'}
    for source, raw in {**payload, template: block}.items():
        put(package / source, raw)
        if source not in m.sources:
            m.sources[source] = Source(digest(raw), digest(raw))
            m.adapter_files['claude-code'] += (source,)
    for source, raw in payload.items():
        put(profile / source, raw)
    settings = dump(profile / 'settings.json', {'hooks': {'Stop': [{'hooks': [
        {'type': 'command', 'command': 'my-unrelated-command'}]}]}, 'unrelated': True})
    install_lib.merge_settings_json(settings, '~/.claude/hooks', 'bash ~/.claude/hooks/sb-statusline.sh',
                                    SB_PERMISSIONS, vault_path=str(vault), tools_path=str(package))
    # The installer uses sys.executable for this field; use the fixture installation's interpreter.
    data = json.loads(settings.read_bytes())
    data['env']['SYMBIOSIS_BRAIN_PYTHON'] = str(python)
    instructions = put(profile / 'CLAUDE.md', b'# Owner instructions\n\n' + block + b'\nOwner addition.\n')
    if defect == 'stale-file':
        put(profile / SKILL, OLD[SKILL])
    elif defect == 'missing-file':
        (profile / command).unlink()
    elif defect == 'missing-setting':
        data['permissions']['allow'].remove('mcp__symbiosis-brain__brain_status')
    elif defect == 'duplicate-hook':
        data['hooks']['Stop'].append(data['hooks']['Stop'][-1])
    elif defect == 'marker-only':
        put(instructions, b'<!-- symbiosis-brain v1: global -->\n')
    elif defect == 'wrong-binding':
        data['env']['SYMBIOSIS_BRAIN_TOOLS'] = str(tmp_path / 'another-installation')
    elif defect == 'managed-override':
        dump(profile / 'settings.local.json', {'disableAllHooks': True})
    dump(settings, data)
    before = snapshot(tmp_path)

    group, = inspect_existing(m, ProfileRoots(home=home)).groups
    connection, = group.connections
    assert connection.runtime.version == '0.7.10'
    assert snapshot(tmp_path) == before
    if defect in {None, 'clean-project'}:
        assert not group.blockers
        assert connection.disposition == 'no-write'
    else:
        reasons = codes(group.blockers)
        assert 'newer-compatibility-unverified' in reasons
        assert connection.disposition == 'blocked'
        if defect == 'marker-only':
            assert 'claude-managed-instructions-unverified' in reasons
        elif defect not in {'stale-file', 'missing-file'}:
            assert 'claude-managed-settings-unverified' in reasons
        if defect == 'registered-project-traversal':
            assert any('traversal-free' in issue.detail for issue in group.blockers)


@pytest.fixture
def packaged_helper(tmp_path):
    from tools import build_update_helper as builder

    # Exercise the zipapp without requiring a development tree to match a past release.
    return builder._package_helper(tmp_path, builder.MANIFEST.read_bytes())


def test_release_helper_rejects_wrong_baseline_and_target(tmp_path):
    from tools import build_update_helper as builder

    wrong_wheel = tmp_path / builder.OLD_WHEEL
    wrong_wheel.write_bytes(b'not the official wheel')
    with pytest.raises(ValueError, match='not the official'):
        builder.build_manifest(wrong_wheel)
    with pytest.raises(ValueError, match='release tag'):
        builder.verify_release('v0.8.0', [], tmp_path / 'symbiosis-brain-update-v0.8.1.pyz')


def test_release_helper_rejects_stale_manifest(tmp_path, monkeypatch):
    from tools import build_update_helper as builder

    manifest = json.loads(builder.MANIFEST.read_bytes())
    targets, manifest['adapters'] = builder.target_resources()
    reminders = {f'skills/brain-save/reminders/{name}.md' for name in ('authoring', 'run')}
    assert reminders <= targets.keys()
    for client in ('claude-code', 'codex', 'opencode'):
        assert reminders <= set(manifest['adapters'][client]['files'])
    assert not manifest['adapters']['mcp']['files']
    manifest['sources'] = {path: {'target': digest(raw)} for path, raw in targets.items()}
    fixture = tmp_path / 'manifest.json'
    monkeypatch.setattr(builder, 'MANIFEST', dump(fixture, manifest))
    assert builder.build_helper(tmp_path / 'matching').is_file()

    manifest['sources']['hooks/brain-sync.sh']['target'] = '0' * 64
    dump(fixture, manifest)
    out = tmp_path / 'stale'
    with pytest.raises(ValueError, match='stale update manifest'):
        builder.build_helper(out)

    assert not out.exists()


def test_packaged_helper_reads_all_open_code_jsonc_roots(tmp_path, packaged_helper):
    node = node_path()
    python, package = runtime(tmp_path / 'runtime')
    vault = tmp_path / 'vault'
    vault.mkdir()
    home = tmp_path / 'home'
    xdg = tmp_path / 'xdg'
    config_dir = tmp_path / 'config-dir'
    configured, _ = opencode(tmp_path / 'config-file', python, package, vault, tmp_path / 'absent')
    explicit = tmp_path / 'explicit'
    sources = [configured]
    for directory in (home / '.config/opencode', xdg / 'opencode', config_dir, explicit):
        config, _ = opencode(directory, python, package, vault, tmp_path / 'absent')
        sources.append(config)
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               XDG_CONFIG_HOME=str(xdg), OPENCODE_CONFIG=str(configured), OPENCODE_CONFIG_DIR=str(config_dir))
    before = snapshot(tmp_path)
    result = subprocess.run([sys.executable, '-I', str(packaged_helper),
                             'inspect', '--node', str(node), '--profile', f'opencode={explicit}'],
                            cwd=tmp_path, env=env, capture_output=True, encoding='utf-8')
    assert result.returncode == 1, result.stderr  # deliberately incomplete synthetic installed package
    report = json.loads(result.stdout)
    assert not report['blockers']
    group, = report['groups']
    assert {Path(c['source']) for c in group['connections']} == set(sources)
    assert len(group['runtimes']) == 1
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('case', ['official', 'other-version', 'entrypoint', 'missing-hash', 'unowned', 'repair'])
def test_verify_opencode_release_transition(tmp_path, case):
    from dataclasses import replace

    from symbiosis_brain.update.adapters import verify_opencode
    from symbiosis_brain.update.inventory import Connection, Group, ProfileRoots, Resource, bundled_manifest
    from symbiosis_brain.update.runner import verify_existing

    m = bundled_manifest()
    assert (m.starting_version, m.target) == ('0.8.1', '0.8.2')
    assert all(m.sources[key].old == m.sources[key].target
               for key in m.adapter_files['opencode'] if key.startswith('opencode/'))
    paths = [tmp_path / 'command' / f'{name}.md' for name in ('brain-init', 'brain-save', 'brain-sync')]
    if case != 'unowned':
        paths.append(tmp_path / 'tui.json')
    c = Connection('opencode', tmp_path, tmp_path / 'opencode.jsonc',
                   resources=[Resource(path, path, 'owned') for path in paths],
                   opencode_repair=case == 'repair')
    if case == 'official':
        from symbiosis_brain.update.inventory import Runtime

        installed = Runtime(tmp_path, tmp_path / 'python', tmp_path / 'base-python', '3.13.12',
                            tmp_path / 'package', m.target, 'pip-venv')
        c.runtime = installed
        c.opencode_receipt_refresh = True
        verify_opencode(c, m, allow_repair=True)
        group = Group((installed,), (c,), tuple(c.resources), ())
        roots = ProfileRoots(home=tmp_path)
        assert verify_existing(group, m, roots).state == 'needs_action'
        c.opencode_receipt_refresh = False
        assert verify_existing(group, m, roots).state == 'no_change'
        return
    if case == 'other-version':
        # A future release that changes the plugin needs an explicit upgrade path.
        key = 'opencode/install/cli.mjs'
        changed_plugin = replace(m.sources[key], target='0' * 64)
        m = replace(m, target='0.8.3', sources=m.sources | {key: changed_plugin})
    if case in {'entrypoint', 'missing-hash'}:
        key = 'opencode/server.ts' if case == 'entrypoint' else 'opencode/tui.tsx'
        changed = replace(m.sources[key], old=None if case == 'missing-hash' else '0' * 64)
        m = replace(m, sources=m.sources | {key: changed})
    with pytest.raises(ValueError):
        verify_opencode(c, m, allow_repair=True)


@pytest.mark.parametrize('version', ['0.8.1', '0.8.2'])
def test_receipt_checks_the_matching_official_transition(version):
    from dataclasses import replace
    from symbiosis_brain.update import inventory

    m = inventory.load_manifest(Path(inventory.__file__).parents[1] / 'data' / f'update-v{version}.json')
    inventory._verify_receipt_release(m)
    key = 'opencode/server.ts'
    tampered = replace(m.sources[key], target='1' * 64)
    with pytest.raises(ValueError):
        inventory._verify_receipt_release(replace(m, sources=m.sources | {key: tampered}))


def test_helper_manifest_contract(tmp_path, packaged_helper):
    with zipfile.ZipFile(packaged_helper) as z:
        assert any(p.endswith('/jsonc-parser/LICENSE.md') for p in z.namelist())
        m = json.loads(z.read('symbiosis_brain/data/update-v0.8.2.json'))
    assert (m['starting_version'], m['target']) == ('0.8.1', '0.8.2')
    assert m['old_wheel_sha256'] == '6904cb15c113d7c11cf85fa88bb5a587ce845e046f152be0e6226f9a37fe6a61'
    assert m['sources']['skills/brain-autolearn/references/action-rule-recipe.md']['old']
    for key in ('opencode/server.ts', 'opencode/tui.tsx'):
        assert m['sources'][key]['old'] == m['sources'][key]['target']
    root = tmp_path / 'empty-home'
    root.mkdir()
    before = snapshot(tmp_path)
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
    env.update(HOME=str(root), USERPROFILE=str(root), APPDATA=str(root), LOCALAPPDATA=str(root))
    run = subprocess.run([sys.executable, '-I', str(packaged_helper), 'inspect', '--json'], cwd=tmp_path,
                         env=env, capture_output=True, encoding='utf-8')
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)['groups'] == []
    assert snapshot(tmp_path) == before

import hashlib
import io
import json
import os
import subprocess
import sys
from zipfile import ZipFile

import pytest
from pathlib import Path

from symbiosis_brain import entry_cli
from symbiosis_brain.update import inspect_cli, runner
from tests.test_update_apply import fake_install, first_hop
from tests.test_update_inventory import dump


def test_bootstrap_updates_existing_connection_once(tmp_path, monkeypatch, capsys):
    manifest, roots, package = first_hop(tmp_path, claude=True)
    config = roots.home / '.claude.json'
    before = config.read_bytes()
    monkeypatch.setattr(inspect_cli, 'profile_roots', lambda: roots)
    monkeypatch.setattr(inspect_cli, 'bundled_manifest', lambda: manifest)
    monkeypatch.setattr(runner, '_verify_cli', lambda *_: None)
    original_update = runner.update_existing
    commands = []

    def manager(command, env, cwd):
        commands.append(command)
        return fake_install(package)

    def update_existing(*args, **kwargs):
        return original_update(*args, **kwargs, manager=manager, locked=lambda *_: ())

    monkeypatch.setattr(runner, 'update_existing', update_existing)
    monkeypatch.setattr(sys, 'argv', ['symbiosis-brain', 'update', '--bootstrap'])

    assert entry_cli.main() == 0
    first = capsys.readouterr().out
    assert first.startswith('installed:')
    assert '0.7.5' in first and 'on disk' in first
    assert 'Restart' in first and 'claude-code' in first
    assert entry_cli.main() == 0
    second = capsys.readouterr().out
    assert second.startswith('no_change:') and 'Restart' not in second
    assert len(commands) == 1
    assert config.read_bytes() == before
    assert (tmp_path / 'vault' / 'sentinel.md').read_bytes() == b'synthetic vault untouched\n'


def test_apply_does_not_infer_bare_binding_from_path(tmp_path, monkeypatch, capsys):
    manifest, roots, _ = first_hop(tmp_path, claude=True)
    config = roots.home / '.claude.json'
    dump(config, {'mcpServers': {'symbiosis-brain': {
        'command': 'symbiosis-brain', 'args': ['serve', '--vault', str(tmp_path / 'vault')],
    }}})
    monkeypatch.setattr(inspect_cli, 'profile_roots', lambda: roots)
    monkeypatch.setattr(inspect_cli, 'bundled_manifest', lambda: manifest)
    monkeypatch.setenv('PATH', str(tmp_path / 'runtime' / ('Scripts' if sys.platform == 'win32' else 'bin')))

    assert inspect_cli.main(['apply']) == 1
    result = capsys.readouterr().out
    assert result.startswith('needs_action:')
    assert 'host-executable-unverified' in result
    assert 'Restart' not in result


def test_apply_reports_approval_and_usable_lock_continuation(capsys, monkeypatch, tmp_path):
    manifest, roots, _ = first_hop(tmp_path)
    monkeypatch.setattr(inspect_cli, 'profile_roots', lambda: roots)
    monkeypatch.setattr(inspect_cli, 'bundled_manifest', lambda: manifest)
    approval_id = 'e' * 64
    path = tmp_path / 'SKILL.md'
    backup = tmp_path / 'backup' / path.name

    def update_existing(_manifest, _roots, approvals, *, uv):
        approval = runner.Approval(approval_id, path, backup, 'replace modified packaged skill')
        return runner.UpdateReport((
            runner.GroupResult('needs_action', 'preflight', (), approvals=() if approvals else (approval,)),
            runner.GroupResult('needs_action', 'close-before-rerun', (), detail=('OpenCode is using python.exe',)),
        ))

    monkeypatch.setattr(runner, 'update_existing', update_existing)
    assert inspect_cli.main(['apply']) == 1
    output = capsys.readouterr().out
    assert f'--approve {approval_id}' in output and str(backup) in output
    assert 'OpenCode is using python.exe' in output and 'rerun' in output
    assert inspect_cli.main(['apply', '--approve', approval_id]) == 1
    assert f'--approve {approval_id}' not in capsys.readouterr().out


def test_apply_discovers_manager_tools_but_not_host_bindings(tmp_path, monkeypatch):
    manifest, roots, _ = first_hop(tmp_path)
    monkeypatch.setattr(inspect_cli, 'profile_roots', lambda: roots)
    monkeypatch.setattr(inspect_cli, 'bundled_manifest', lambda: manifest)
    for name in ('uv', 'node'):
        exe = tmp_path / (name + ('.exe' if sys.platform == 'win32' else ''))
        exe.touch()
        exe.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path))
    monkeypatch.delenv('UV_TOOL_DIR', raising=False)
    monkeypatch.delenv('UV_TOOL_BIN_DIR', raising=False)
    tools, bin_dir = tmp_path / 'Actual uv tools', tmp_path / 'Actual uv bin'

    def run(command, **kwargs):
        assert command[0].is_absolute() and command[0].stem == 'uv'
        assert command[1:4] == ('--no-config', 'tool', 'dir')
        path = bin_dir if command[-1] == '--bin' else tools
        return inspect_cli.subprocess.CompletedProcess(command, 0, stdout=f'{path}\n'.encode())

    monkeypatch.setattr(inspect_cli.subprocess, 'run', run)

    def update_existing(_manifest, discovered, _approvals, *, uv):
        assert uv.parent == discovered.node.parent == tmp_path
        assert uv.stem == 'uv' and discovered.node.stem == 'node'
        assert discovered.uv_tool_dir == tools and discovered.uv_tool_bin_dir == bin_dir
        assert not discovered.host_executables
        return runner.UpdateReport((runner.GroupResult('no_change', 'verified', ()),))

    monkeypatch.setattr(runner, 'update_existing', update_existing)
    assert inspect_cli.main(['apply']) == 0


def _asset_bytes(target='0.7.9'):
    raw = io.BytesIO()
    with ZipFile(raw, 'w') as archive:
        archive.writestr(f'symbiosis_brain/data/update-v{target}.json', json.dumps({'target': target}))
        archive.writestr('__main__.py', "import sys; print('installed: résumé', flush=True)\n")
    return raw.getvalue()


def _official_release(monkeypatch, *, target='0.7.9', payload=None, metadata=None):
    from symbiosis_brain.update import command, release_status
    from dataclasses import replace

    monkeypatch.setattr(command, '_runtime', lambda: replace(release_status.current_runtime(), installed_version='0.7.8'), raising=False)
    files = [
        {'filename': 'symbiosis_brain-9.0.0-py3-none-any.whl', 'requires-python': '>=90', 'yanked': False},
        {'filename': f'symbiosis_brain-{target}-py3-none-any.whl', 'requires-python': '>=3.12', 'yanked': False},
    ]
    monkeypatch.setattr(release_status, '_public_files', lambda: files)
    data = _asset_bytes(target) if payload is None else payload
    api_url, asset_url = release_status._urls(target)[2::2]
    asset = dict(name=f'symbiosis-brain-update-v{target}.pyz', state='uploaded', size=len(data),
                 digest=f'sha256:{hashlib.sha256(data).hexdigest()}', browser_download_url=asset_url)
    asset.update(metadata or {})
    metadata = dict(tag_name=f'v{target}', draft=False, prerelease=False, assets=[asset])

    def fetch(url, *_):
        assert url == api_url
        return json.dumps(metadata).encode()

    monkeypatch.setattr(release_status, '_fetch', fetch)
    monkeypatch.setattr(command, '_download', lambda url, _size: data if url == asset_url else pytest.fail(url), raising=False)
    return command


@pytest.mark.parametrize('metadata', [
    {'browser_download_url': 'https://example.test/other.pyz'}, {'digest': 'sha256:' + '0' * 64}, {'size': 1},
])
def test_installed_update_rejects_unverified_release_asset(tmp_path, monkeypatch, capsys, metadata):
    command = _official_release(monkeypatch, metadata=metadata)
    monkeypatch.setattr(command, '_launch', lambda *_: pytest.fail('unverified asset executed'), raising=False)
    assert command.main([]) == 1
    assert capsys.readouterr().out.startswith('needs_action:')


def test_installed_update_rejects_wrong_bundled_target(monkeypatch, capsys):
    command = _official_release(monkeypatch, payload=_asset_bytes('0.7.6'))
    monkeypatch.setattr(command, '_launch', lambda *_: pytest.fail('wrong release executed'), raising=False)
    assert command.main([]) == 1
    assert capsys.readouterr().out.startswith('needs_action:')


@pytest.mark.parametrize('target', ['0.7.9', '0.7.8'])
def test_installed_update_selects_compatible_release_and_verifies_repeat(monkeypatch, target):
    command = _official_release(monkeypatch, target=target)

    def launch(asset, filename, approvals, tray):
        assert asset == _asset_bytes(target)
        assert filename == f'symbiosis-brain-update-v{target}.pyz'
        assert not approvals and not tray
        return 0

    monkeypatch.setattr(command, '_launch', launch, raising=False)
    assert command.main([]) == 0


def test_installed_update_fails_closed_when_offline(monkeypatch, capsys):
    from symbiosis_brain.update import release_status
    command = _official_release(monkeypatch)

    def offline():
        raise OSError('network unavailable')

    monkeypatch.setattr(release_status, '_public_files', offline)
    assert command.main([]) == 1
    assert 'needs_action:' in capsys.readouterr().out


@pytest.mark.parametrize('tray', [True, False])
def test_external_worker_isolated_and_inherits_redirected_output(tmp_path, tray):
    # The outer process represents the widget or agent: read to EOF after launcher exit.
    if sys.prefix == sys.base_prefix:
        pytest.skip('an isolated launcher environment is required')
    from tools.build_update_helper import _package_helper

    src = Path(__file__).resolve().parents[1] / 'src'
    manifest_path = src / 'symbiosis_brain' / 'data' / 'update-v0.7.10.json'
    archive = _package_helper(tmp_path, manifest_path.read_bytes())
    home = tmp_path / 'home'
    home.mkdir()
    stub = tmp_path / 'launcher.py'
    stub.write_text(f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(src)!r})
from symbiosis_brain.update.command import _launch
helper = Path(sys.argv[1])
raise SystemExit(_launch(helper.read_bytes(), helper.name, [], {tray!r}))
""", encoding='utf-8')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('UV_TOOL_', 'XDG_', 'OPENCODE_'))
           and k not in ('APPDATA', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME')}
    env.update(TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path), HOME=str(home),
               USERPROFILE=str(home), PATH='')
    result = subprocess.run((sys.executable, '-I', str(stub), str(archive)), stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=25, env=env)
    expected_code = (0 if tray else 3) if os.name == 'nt' else 1
    assert result.returncode == expected_code, result.stderr
    text = result.stdout.decode('utf-8')
    assert text.startswith('needs_action:') and 'no verified existing connections' in text


def test_installed_update_leaves_editable_installation_unchanged(tmp_path, monkeypatch, capsys):
    from importlib.metadata import PathDistribution

    from symbiosis_brain.update import command, release_status

    metadata = tmp_path / 'symbiosis_brain-0.7.8.dist-info'
    metadata.mkdir()
    (metadata / 'direct_url.json').write_text('{"dir_info":{"editable":true}}', encoding='utf-8')
    (metadata / 'RECORD').write_text('symbiosis_brain-0.7.8.dist-info/direct_url.json,,\n', encoding='utf-8')
    monkeypatch.setattr(command, 'distribution', lambda _: PathDistribution(metadata))
    monkeypatch.setattr(release_status, '_public_files', lambda: pytest.fail('editable update reached the network'))
    assert command.main([]) == 1
    assert 'editable installation was left unchanged' in capsys.readouterr().out


def test_installed_update_rejects_cross_origin_asset_redirect():
    from urllib.request import Request

    from symbiosis_brain.update.command import _AssetRedirect

    source = Request('https://github.com/project/repo/releases/download/v1.0.0/helper.pyz')
    handler = _AssetRedirect()
    good = 'https://release-assets.githubusercontent.com/asset?token=redacted'
    assert handler.redirect_request(source, None, 302, 'Found', {}, good).full_url == good
    for url in ('https://example.test/asset', 'http://release-assets.githubusercontent.com/asset',
                'https://release-assets.githubusercontent.com@example.test/asset'):
        with pytest.raises(ValueError, match='unexpected release asset redirect'):
            handler.redirect_request(source, None, 302, 'Found', {}, url)
    with pytest.raises(ValueError, match='unexpected release asset redirect'):
        handler.redirect_request(Request(good), None, 302, 'Found', {}, good)

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from urllib.error import HTTPError

import pytest
from packaging.tags import Tag

SIMPLE = 'https://pypi.org/simple/symbiosis-brain/'
GUIDE = 'https://github.com/Krill113/symbiosis-brain/blob/v0.7.10/docs/updating-brain.md'
RAW = 'https://raw.githubusercontent.com/Krill113/symbiosis-brain/v0.7.10/docs/updating-brain.md'
API = 'https://api.github.com/repos/Krill113/symbiosis-brain/releases/tags/v0.7.10'
ASSET = 'https://github.com/Krill113/symbiosis-brain/releases/download/v0.7.10/symbiosis-brain-update-v0.7.10.pyz'


def wheel(version, *, tags='py3-none-any', requires='>=3.12', yanked=False):
    return {'filename': f'symbiosis_brain-{version}-{tags}.whl', 'requires-python': requires, 'yanked': yanked}


@pytest.fixture
def release(tmp_path, monkeypatch):
    from symbiosis_brain.update import release_status as rs

    monkeypatch.setenv('SYMBIOSIS_BRAIN_UPDATE_CHECK', 'on')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'cache'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    runtime = rs.RuntimeIdentity(tmp_path / 'runtime', '0.7.5', '3.13.1', frozenset({Tag('py3', 'none', 'any')}), '0.7.4')
    monkeypatch.setattr(rs, 'current_runtime', lambda **_: runtime)
    return rs, runtime


def serve_release(rs, monkeypatch, *, rows=None, ready=True, calls=None):
    def fetch(url, accept, limit):
        if calls is not None:
            calls.append(url)
        if url == SIMPLE:
            assert accept == 'application/vnd.pypi.simple.v1+json'
            return json.dumps({'name': 'symbiosis-brain', 'files': rows if rows is not None else [wheel('0.7.10')]}).encode()
        if url == RAW:
            return (b'# Updating Brain\n<!-- symbiosis-brain-update v0.7.10 -->\n' + ASSET.encode()) if ready else b'Wrong guide'
        if url == API:
            return json.dumps({'tag_name': 'v0.7.10', 'draft': False, 'prerelease': False, 'assets': [
                {'name': 'symbiosis-brain-update-v0.7.10.pyz', 'state': 'uploaded', 'size': 100, 'browser_download_url': ASSET}]}).encode()
        raise AssertionError(f'unexpected URL: {url}')
    monkeypatch.setattr(rs, '_fetch', fetch)


def test_selects_compatible_non_yanked_stable_artifact(release, monkeypatch):
    from dataclasses import replace

    rs, runtime = release
    calls = []
    serve_release(rs, monkeypatch, calls=calls, rows=[wheel('0.7.9'), wheel('0.7.10'), wheel('0.8.0rc1'),
                  wheel('0.8.1', yanked='withdrawn'), wheel('0.8.2', requires='>=3.14'),
                  wheel('0.8.3', tags='cp313-cp313-manylinux_2_17_x86_64'), wheel('0.8.4', requires='broken'),
                  {'filename': 'symbiosis_brain-9.0.0.tar.gz', 'yanked': False, 'requires-python': None}])
    rs.refresh_release_cache()
    status = rs.read_release_status(runtime)
    assert (status.state, status.available_version, status.guide_url) == ('available', '0.7.10', GUIDE)
    assert (status.installed_version, status.running_version) == ('0.7.5', '0.7.4')
    assert rs.read_release_status(replace(runtime, installed_version='0.8.5')).state == 'current'
    assert rs.read_release_status(replace(runtime, python_version='3.11.0')).state == 'current'
    rs.refresh_release_cache()
    assert calls == [SIMPLE, RAW, API]


def test_missing_guide_suppresses_update_prompt(release, monkeypatch):
    rs, runtime = release
    serve_release(rs, monkeypatch, ready=False)
    rs.refresh_release_cache()
    status = rs.read_release_status(runtime)
    assert status.state == 'guide_pending' and status.guide_url is None
    assert not rs.take_notice(runtime, channel='agent')


def test_missing_asset_is_not_ready_even_when_guide_is_tagged(release, monkeypatch):
    rs, runtime = release
    serve_release(rs, monkeypatch)
    fetch = rs._fetch

    def without_asset(url, *args):
        return b'{"tag_name":"v0.7.10","draft":false,"prerelease":false,"assets":[]}' if url == API else fetch(url, *args)

    monkeypatch.setattr(rs, '_fetch', without_asset)
    rs.refresh_release_cache()
    assert rs.read_release_status(runtime).state == 'guide_pending'
    assert not rs.take_notice(runtime, channel='agent')


def test_independent_notice_dedup_and_missed_notice(release, monkeypatch):
    from dataclasses import replace

    rs, runtime = release
    assert not rs.take_notice(runtime, channel='agent')
    serve_release(rs, monkeypatch)
    rs.refresh_release_cache()
    assert rs.read_release_status(runtime).state == 'available'  # passive
    assert rs.take_notice(runtime, channel='agent')
    assert not rs.take_notice(runtime, channel='agent')
    assert rs.read_release_status(runtime).guide_url == GUIDE
    assert rs.take_notice(replace(runtime, prefix=runtime.prefix.with_name('another')), channel='agent')


def test_opt_out_and_offline_cache(release, monkeypatch):
    rs, runtime = release
    assert rs.read_release_status(runtime).state == 'never_checked'
    serve_release(rs, monkeypatch)
    now = rs.time.time()
    rs.refresh_release_cache()
    monkeypatch.setattr(rs.time, 'time', lambda: now + 86401)
    assert rs.read_release_status(runtime).state == 'stale'
    calls = []

    def offline(*_):
        calls.append(True)
        raise OSError('fixture offline')

    monkeypatch.setattr(rs, '_fetch', offline)
    rs.refresh_release_cache()
    rs.refresh_release_cache()
    assert rs.read_release_status(runtime).state == 'offline'
    assert not rs.take_notice(runtime, channel='agent')
    assert calls == [True]
    monkeypatch.setenv('SYMBIOSIS_BRAIN_UPDATE_CHECK', 'off')
    rs.refresh_release_cache(force=True)
    assert rs.read_release_status(runtime).state == 'disabled'
    assert calls == [True]


@pytest.mark.parametrize('bad_metadata', [True, False])
def test_failed_automatic_check_waits_a_day(release, monkeypatch, bad_metadata):
    rs, _ = release
    now = rs.time.time()
    calls = []
    serve_release(rs, monkeypatch, ready=False, calls=calls)
    fixture = rs._fetch

    def fetch(url, *args):
        if bad_metadata:
            calls.append(url)
            raise OSError('synthetic offline')
        return fixture(url, *args)

    monkeypatch.setattr(rs, '_fetch', fetch)
    monkeypatch.setattr(rs.time, 'time', lambda: now)
    rs.refresh_release_cache()
    expected = [SIMPLE] if bad_metadata else [SIMPLE, RAW]
    monkeypatch.setattr(rs.time, 'time', lambda: now + 86399)
    rs.refresh_release_cache()
    assert calls == expected
    monkeypatch.setattr(rs.time, 'time', lambda: now + 86401)
    rs.refresh_release_cache()
    assert calls == expected * 2


@pytest.mark.parametrize(('rows', 'state'), [
    ([{}, {'filename': 'not-a-wheel.whl', 'yanked': False, 'requires-python': None}], 'offline'),
    ([wheel('0.8.0', requires='>=3.14')], 'current'),
    ([wheel('0.8.0', yanked='withdrawn')], 'current'),
    ([{'filename': 'symbiosis_brain-0.8.0.tar.gz', 'yanked': False, 'requires-python': None}], 'current'),
])
def test_bad_file_records_are_not_a_successful_empty_comparison(release, monkeypatch, rows, state):
    rs, runtime = release
    serve_release(rs, monkeypatch, rows=rows)
    rs.refresh_release_cache()
    status = rs.read_release_status(runtime)
    assert status.state == state
    assert bool(status.checked_at) == (state == 'current')


def test_public_request_does_not_send_local_paths_or_follow_redirect(release, monkeypatch):
    rs, _ = release
    import urllib.request
    from email.message import Message
    from io import BytesIO
    from urllib.response import addinfourl

    sent = []

    class FixtureTransport(urllib.request.HTTPSHandler):
        def https_open(self, request):
            sent.append((request.full_url, request.header_items()))
            headers = Message()
            headers['Location'] = 'https://example.invalid/leak'
            response = addinfourl(BytesIO(), headers, request.full_url, 302)
            response.msg = 'redirect'
            return response

    build = urllib.request.build_opener
    monkeypatch.setattr(rs, 'build_opener', lambda *handlers: build(*handlers, FixtureTransport()))
    with pytest.raises(OSError):
        rs._fetch(SIMPLE, 'application/vnd.pypi.simple.v1+json', 1024)
    assert [(url, dict(headers)) for url, headers in sent] == [(SIMPLE, {
        'Host': 'pypi.org', 'Accept': 'application/vnd.pypi.simple.v1+json', 'User-agent': 'symbiosis-brain'})]


def test_two_processes_make_one_check(release, tmp_path):
    rs, _ = release
    script = r'''
import json, sys, time
from pathlib import Path
from symbiosis_brain.update import release_status as rs
root, ready = map(Path, sys.argv[1:])
def fixture(url, *args):
    with (root / 'calls').open('ab') as f: f.write(b'check\n')
    ready.touch()
    until = time.monotonic() + 8
    while not (root / 'release').exists() and time.monotonic() < until: time.sleep(.025)
    return b'{"name":"symbiosis-brain","files":[]}'
rs._fetch = fixture
rs.refresh_release_cache()
'''
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR', 'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'XDG_CACHE_HOME', 'SYMBIOSIS_BRAIN_UPDATE_CHECK') if k in os.environ}
    ready = tmp_path / 'ready'
    cmd = [sys.executable, '-I', '-c', script, str(tmp_path), str(ready)]
    with subprocess.Popen(cmd, cwd=tmp_path, env=env) as first:
        try:
            import time
            deadline = time.monotonic() + 8
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.025)
            assert ready.exists()
            result = subprocess.run(cmd, cwd=tmp_path, env=env, timeout=5)
            assert result.returncode == 0
        finally:
            (tmp_path / 'release').touch()
        assert first.wait(timeout=8) == 0
    assert (tmp_path / 'calls').read_bytes() == b'check\n'


@pytest.fixture
def status_index(tmp_path, monkeypatch):
    from symbiosis_brain import server
    from symbiosis_brain.search import SearchEngine
    from symbiosis_brain.storage import Storage

    storage = Storage(tmp_path / '.index' / 'brain.db')
    try:
        monkeypatch.setattr(server, '_storage', storage)
        monkeypatch.setattr(server, '_search', SearchEngine(storage))
        monkeypatch.setattr(server, '_embedding_transition_pending', None)
        yield
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_startup_and_status_never_wait_for_network(release, monkeypatch, tmp_path, status_index):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from symbiosis_brain import server

    rs, runtime = release
    started, finish, transport, finished = (threading.Event() for _ in range(4))

    def slow(*_):
        started.set()
        try:
            assert finish.wait(5)
            return b'{"name":"symbiosis-brain","files":[]}'
        finally:
            finished.set()

    monkeypatch.setattr(rs, '_fetch', slow)
    monkeypatch.setattr(server, '_setup_logging', lambda *_: None)
    monkeypatch.setattr(server, 'start_parent_watchdog', lambda **_: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(server, '_init', lambda *_: None)
    monkeypatch.setattr(server, '_ready', None)
    monkeypatch.setattr(server, '_vault_path', tmp_path)

    @asynccontextmanager
    async def stdio():
        transport.set()
        yield None, None

    status_checked = False

    async def run(*_):
        nonlocal status_checked
        assert await asyncio.to_thread(started.wait, 2)
        result = await asyncio.wait_for(server.call_tool('brain_status', {}), .5)
        assert 'Brain running version: 0.7.4' in result[0].text
        assert 'never_checked' in result[0].text
        assert not finish.is_set()
        status_checked = True

    monkeypatch.setattr(server, 'stdio_server', stdio)
    monkeypatch.setattr(server.app, 'run', run)
    try:
        await asyncio.wait_for(server._run_server(tmp_path), 2)
        assert status_checked
        assert started.is_set() and transport.is_set() and not finished.is_set()
    finally:
        finish.set()
        await asyncio.to_thread(finished.wait, 2)


def test_explicit_refresh_bypasses_daily_cache_without_claiming_notice(release, monkeypatch, capsys):
    from symbiosis_brain import install_cli

    rs, runtime = release
    calls = []
    serve_release(rs, monkeypatch, calls=calls)
    rs.refresh_release_cache()
    args = install_cli.build_parser().parse_args(['update-status', '--refresh', '--json'])
    assert args.func(args) == 0
    assert json.loads(capsys.readouterr().out)['state'] == 'available'
    assert calls == [SIMPLE, RAW, API] * 2
    assert rs.take_notice(runtime, channel='agent')


@pytest.mark.parametrize(('origin', 'editable'), [
    ('{"dir_info":{"editable":true}}', True),
    ('{"dir_info":{"editable":false}}', False),
    (None, False),
    ('invalid', False),
])
def test_update_status_editable_hint(release, tmp_path, monkeypatch, capsys, origin, editable):
    from importlib.metadata import PathDistribution

    from symbiosis_brain import install_cli
    from symbiosis_brain.update import command

    rs, _ = release
    serve_release(rs, monkeypatch)
    rs.refresh_release_cache()
    metadata = tmp_path / 'symbiosis_brain-0.7.5.dist-info'
    metadata.mkdir()
    if origin is not None:
        (metadata / 'direct_url.json').write_text(origin, encoding='utf-8')
        (metadata / 'RECORD').write_text(f'{metadata.name}/direct_url.json,,\n', encoding='utf-8')
    monkeypatch.setattr(command, 'distribution', lambda _: PathDistribution(metadata))

    parser = install_cli.build_parser()
    args = parser.parse_args(['update-status', '--json'])
    assert args.func(args) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['state'] == 'available'
    args = parser.parse_args(['update-status'])
    assert args.func(args) == 0
    text = capsys.readouterr().out
    if editable:
        assert status['update_path'] == 'source-checkout'
        assert 'source checkout' in text
    else:
        assert 'update_path' not in status
        assert 'source checkout' not in text


@pytest.mark.asyncio
async def test_bootstrap_kicks_due_check_without_waiting(release, monkeypatch, tmp_path, status_index):
    from symbiosis_brain import server

    rs, runtime = release
    serve_release(rs, monkeypatch)
    now = rs.time.time()
    rs.refresh_release_cache()
    monkeypatch.setattr(rs.time, 'time', lambda: now + 86401)
    started, finish = threading.Event(), threading.Event()
    fetch = rs._fetch

    def slow(url, *args):
        if url == SIMPLE:
            started.set()
            assert finish.wait(5)
        return fetch(url, *args)

    monkeypatch.setattr(rs, '_fetch', slow)
    workers = []
    start = rs.start_refresh

    def record(*args, **kwargs):
        workers.append(start(*args, **kwargs))

    monkeypatch.setattr(rs, 'start_refresh', record)
    monkeypatch.setattr(server, '_ready', None)
    monkeypatch.setattr(server, '_vault_path', tmp_path)
    try:
        diagnostic = (await server.call_tool('brain_status', {}))[0].text
        assert 'Release check: stale' in diagnostic and not workers
        bootstrap = (await asyncio.wait_for(server.call_tool('brain_status', {'bootstrap': True}), .5))[0].text
        assert 'Release check: stale' in bootstrap and 'Update notice:' not in bootstrap
        assert await asyncio.to_thread(started.wait, 1)
    finally:
        finish.set()
        for worker in workers:
            if worker:
                worker.join(2)
    assert rs.read_release_status(runtime).state == 'available'


@pytest.mark.asyncio
async def test_diagnostic_status_then_bootstrap_only_once(release, monkeypatch, tmp_path, capsys, status_index):
    from symbiosis_brain import install_cli, server

    rs, _ = release
    serve_release(rs, monkeypatch)
    rs.refresh_release_cache()
    monkeypatch.setattr(server, '_ready', None)
    monkeypatch.setattr(server, '_vault_path', tmp_path)
    args = install_cli.build_parser().parse_args(['update-status', '--json'])
    assert args.func(args) == 0
    assert json.loads(capsys.readouterr().out)['available_version'] == '0.7.10'
    diagnostic = (await server.call_tool('brain_status', {}))[0].text
    assert '0.7.10' in diagnostic and 'Update notice:' not in diagnostic
    bootstrap = (await server.call_tool('brain_status', {'bootstrap': True}))[0].text
    assert f'Update notice: Symbiosis Brain 0.7.10 is available. {GUIDE}' in bootstrap
    assert 'Update notice:' not in (await server.call_tool('brain_status', {'bootstrap': True}))[0].text
    assert '0.7.10' in (await server.call_tool('brain_status', {}))[0].text
"""Client boundary tests without requiring Hermes or a second MCP SDK in CI."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

from symbiosis_brain.adapters.hermes import plugin


TEXT = 'Inspect the amber rotor before packing.'


@pytest.fixture
def host(tmp_path, monkeypatch):
    owner = '111'
    executable = tmp_path / 'symbiosis-brain.exe'
    executable.touch()
    root = tmp_path / 'vault'
    root.mkdir()
    original = plugin._lookup
    server = dict(command=str(executable), args=['serve', '--vault', str(root)],
                  env={'SYMBIOSIS_BRAIN_CROSS_PROJECT': '0'})
    raw = NS(text=TEXT, chat=NS(type='private', id=111), from_user=NS(id=111, is_bot=False))
    event = NS(raw_message=raw, internal=False, inherit_channel_pin=False, text=TEXT)
    fields = dict(PLATFORM='telegram', CHAT_TYPE='dm', ACTOR_ID=owner, CHAT_ID=owner)
    monkeypatch.setitem(sys.modules, 'gateway.session_context', NS(
        _SESSION_TURN_EVENT=NS(get=lambda: event),
        bound_session_env=lambda key: fields.get(key.removeprefix('HERMES_SESSION_'), '')))
    monkeypatch.setitem(sys.modules, 'hermes_constants', NS(get_hermes_home=lambda: tmp_path))
    config = {'mcp_servers': {'sb': server}}
    raw_config = {'mcp_servers': {'sb': server.copy()}}
    monkeypatch.setitem(sys.modules, 'hermes_cli.config', NS(load_config_readonly=lambda: config,
                                                            read_raw_config_readonly=lambda: raw_config))
    hooks, calls, skills, guidance = {}, [], {}, []
    ctx = NS(register_hook=hooks.__setitem__, register_skill=skills.__setitem__,
             register_system_prompt_section=lambda key, text: guidance.append(text),
             get_config=lambda key: owner, session_surface=lambda: fields['PLATFORM'],
             turn_origin=lambda: None, fork_origin=lambda: '')
    monkeypatch.setattr(plugin, '_skills', lambda cmd: Path(__file__).parents[1] / 'skills')
    def lookup(binding, query, cwd):
        calls.append((query, cwd))
        return 'GLOBAL_CANARY'
    monkeypatch.setattr(plugin, '_lookup', lookup)
    plugin.register(ctx)
    def invoke(**kwargs):
        return hooks['pre_llm_call'](user_message=kwargs.pop('text', TEXT), platform=fields['PLATFORM'], session_id='session',
                                     sender_id=owner, conversation_history=['HISTORY'], **kwargs)
    return NS(**locals())


def test_plain_owner_dm_is_global_and_registers_read_only_skills(host):
    assert 'GLOBAL_CANARY' in host.invoke()['context']
    assert host.calls == [(TEXT, None)]
    assert {'brain-init', 'brain-save', 'brain-recall', 'brain-autolearn'} <= host.skills.keys()
    assert 'sb:brain-init' in host.guidance[0]


@pytest.mark.parametrize('prepared', [TEXT + ' (https://example.org)', TEXT + '\nAnother owner message.'])
def test_hermes_prepared_owner_text_is_the_query(host, prepared):
    host.event.text = prepared
    assert host.invoke(text=prepared)
    assert host.calls == [(prepared, None)]


@pytest.mark.parametrize('bad', ['internal', 'inherit_channel_pin', 'raw_message', 'mixed', 'group',
                                 'changed', 'stranger', 'disabled', 'fork', 'child', 'batch', 'unknown'])
def test_uncertain_turn_never_starts_lookup(host, bad):
    if bad in ('internal', 'inherit_channel_pin'):
        setattr(host.event, bad, True)
    elif bad == 'raw_message':
        host.event.raw_message = None
    elif bad == 'mixed':
        host.fields['ACTOR_ID'] = ''
    elif bad == 'group':
        host.fields['CHAT_TYPE'] = 'group'
    elif bad == 'changed':
        host.server['args'][-1] = str(host.tmp_path)
    elif bad == 'stranger':
        host.raw.from_user.id = 222
    elif bad == 'disabled':
        host.server['enabled'] = False
    elif bad == 'fork':
        host.ctx.fork_origin = lambda: 'background_review'
    elif bad == 'batch':
        host.event.text += 'second message'
    elif bad == 'unknown':
        host.fields['PLATFORM'] = 'other'
    assert host.invoke(parent_session_id='parent' if bad == 'child' else '') is None
    assert not host.calls


def test_nonmatching_turn_does_not_reuse_raw_text(host):
    assert host.invoke(text=TEXT + ' enriched') is None
    assert not host.calls


def test_live_native_queue_keeps_text_not_a_replayed_route(host):
    event = host.event
    event.raw_message = None
    event._restored_native_input = True
    event._adapter_drains_after = True
    event._admission_id = 'foreground'
    event.message_type = NS(value='text')
    event.media_urls = []
    event.allow_gateway_control = True
    event.source = NS(is_bot=False, user_id='111', chat_id='111')
    origin = NS(raw_message=host.raw)
    authority = NS(marker_adopters={'foreground': origin})
    event._drain_claim = (authority, None, {})
    for command in ['/retry', '/my-skill']:
        host.raw.text = command
        assert host.invoke() is None and not host.calls
    host.raw.text = TEXT
    origin._fifo_only = True
    assert host.invoke() is None and not host.calls
    origin._fifo_only = False
    authority.marker_adopters.clear()
    assert host.invoke() is None and not host.calls
    authority.marker_adopters['foreground'] = origin
    assert 'GLOBAL_CANARY' in host.invoke()['context']
    for key, value in [('_adapter_drains_after', False), ('_restored_native_input', False),
                       ('_admission_id', None), ('internal', True), ('inherit_channel_pin', True),
                       ('media_urls', ['voice']), ('allow_gateway_control', False)]:
        previous = getattr(event, key)
        setattr(event, key, value)
        assert host.invoke() is None
        setattr(event, key, previous)
    assert host.calls == [(TEXT, None)]


def test_actor_change_during_lookup_discards_data(host, monkeypatch):
    def switch(*args):
        host.fields['ACTOR_ID'] = ''
        return host.lookup(*args)
    monkeypatch.setattr(plugin, '_lookup', switch)
    assert host.invoke() is None
    assert host.calls == [(TEXT, None)]


@pytest.mark.parametrize('bad', ['url', 'last-good', 'expanded', 'home', 'auto-skill', 'media'])
def test_unsupported_binding_or_message_skips_lookup(host, bad, monkeypatch):
    if bad == 'url':
        host.server['url'] = ''
    elif bad == 'last-good':
        host.raw_config.clear()
    elif bad == 'expanded':
        host.raw_config['mcp_servers']['sb']['command'] = '${BRAIN}'
    elif bad == 'home':
        monkeypatch.setattr(sys.modules['hermes_constants'], 'get_hermes_home', lambda: host.root)
    elif bad == 'auto-skill':
        host.event.auto_skill = 'other'
    else:
        host.event.media_urls = ['attachment']
    assert host.invoke() is None
    assert not host.calls


@pytest.mark.parametrize('explicit,backend,expect_project', [(False, 'local', False), (None, 'local', False),
                                                            (True, 'ssh', False), (True, 'local', True)])
def test_explicit_local_workspace_only(host, monkeypatch, explicit, backend, expect_project):
    import json
    host.fields['PLATFORM'] = 'desktop'
    host.ctx.turn_client = lambda: {'name': 'desktop'}
    cwd = str(host.tmp_path)
    policy = NS(request_json=json.dumps({'cwd': cwd, 'cwd_explicit': explicit}),
                terminal_json=json.dumps({'TERMINAL_ENV': backend}), cwd=cwd)
    monkeypatch.setitem(sys.modules, 'gateway.session_policy', NS(active_policy=lambda: policy))
    monkeypatch.setitem(sys.modules, 'agent.runtime_cwd', NS(scoped_session_cwd=lambda: cwd))
    assert host.invoke()
    assert host.calls == [(TEXT, cwd if expect_project else None)]
    host.event._drain_claim = (None, None, {'batch_ids': ['second']})
    assert not host.invoke() and len(host.calls) == 1


def test_timeout_keeps_only_flushed_baseline(host, monkeypatch):
    monkeypatch.setattr(plugin, '_lookup', host.original)
    def run(cmd, *, input, stdout, env, **kwargs):
        assert b'HISTORY' not in input and b'111' not in input
        assert env['HF_HUB_OFFLINE'] == '1' and 'HERMES_SESSION_CHAT_ID' not in env
        assert env['SYMBIOSIS_BRAIN_CROSS_PROJECT'] == '0'
        stdout.write(b'"BASELINE"\n"partial')
        raise subprocess.TimeoutExpired(cmd, 3)
    monkeypatch.setattr(subprocess, 'run', run)
    result = host.invoke()['context']
    assert 'BASELINE' in result and 'partial' not in result

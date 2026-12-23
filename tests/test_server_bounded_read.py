import json
from hashlib import sha256
from pathlib import Path

import pytest
from mcp import types

from tests.test_server_append_patch import initialized_server  # noqa: F401
from symbiosis_brain import server

LIMIT = 32 * 1024
PATH = 'wiki/read.md'


def seed(vault, raw, path=PATH):
    (vault / path).write_bytes(raw)
    server._sync.sync_one(path)


async def read(**args):
    req = types.CallToolRequest(method='tools/call', params=types.CallToolRequestParams(
        name='brain_read', arguments={'path': PATH, **args}))
    result = await server.app.request_handlers[types.CallToolRequest](req)
    wire = types.JSONRPCResponse(jsonrpc='2.0', id=1, result=result.model_dump(
        by_alias=True, mode='json', exclude_none=True)).model_dump_json(by_alias=True, exclude_none=True)
    encoded = wire.partition('"result":')[2][:-1].encode('utf-8')
    assert len(encoded) <= LIMIT, len(encoded)
    return json.loads(encoded)['content'][0]['text'], len(encoded)


@pytest.mark.parametrize('view', ['raw', 'outline'])
async def test_read_wire_bound(initialized_server, tmp_vault_with_taxonomy, view):
    large = ('я🙂"\\\t' * 18000).encode()
    raw = b'---\ntitle: Example\ngist: ' + b'G' * 50000 + b'\n---\n## ' + large + b'\n' + b'## Other\n' * 2500
    seed(tmp_vault_with_taxonomy, raw)
    text, _ = await read()
    assert text.startswith('Error: READ_TOO_LARGE') and 'Other' not in text
    args = {'view': view}
    values = []
    n = 0
    for _ in range(100):
        page = json.loads((await read(**args))[0])
        assert page['revision'] == sha256(raw).hexdigest()
        values.append(page.get('text') if view == 'raw' else page['entries'])
        assert not page['whole']
        if page['complete']:
            assert 'next_position' not in page
            break
        assert page['next_position']['offset'] > n
        n = page['next_position']['offset']
        args['position'] = page['next_position']
    else:
        pytest.fail('pagination did not terminate')
    if view == 'raw':
        assert ''.join(values).encode() == raw
    else:
        headings = [entry for page in values for entry in page]
        assert len(headings) == 2501 and headings[0]['name_truncated']
        assert headings[-1]['name'] == 'Other' and not headings[-1]['name_truncated']
    for invalid in [{'path': ['x' * 50000]}, {'path': '\\' * 50000}, {'view': {'x': 'X' * 50000}},
                    {'view': 'raw', 'position': 'X' * 50000}]:
        assert (await read(**invalid))[0].startswith('Error:')


async def test_direct_section_selection(initialized_server, tmp_vault_with_taxonomy):
    target = '  ### Same\r\n'.encode() + ('я🙂' * 16000).encode() + b'\n'
    raw = (b'---\ntitle: Read\ngist: Example\n---\n## # Example\nLiteral\n## Example\nBare\n'
           b'## Before\n' + b'x' * 50000 + b'\n## Same\nFirst\n```\n## Ghost\n```\n'
           + target + b'   #### Child\nNot returned\n## Final\nDone')
    seed(tmp_vault_with_taxonomy, raw)
    literal = json.loads((await read(view='section', section='# Example'))[0])
    assert literal['text'] == '## # Example\nLiteral\n'
    assert literal['whole'] and literal['complete']
    assert (await read(view='section', section='Same'))[0].startswith('Error:')
    outline = json.loads((await read(view='outline'))[0])
    matches = [h for h in outline['entries'] if h['name'] == 'Same']
    offset = matches[-1]['heading_offset']
    rev = outline['revision']
    assert offset == raw.index(target)
    args = dict(view='section', heading_offset=offset, expected_revision=rev)
    first = json.loads((await read(**args))[0])
    assert first['text'].startswith('  ### Same\r\n') and not first['complete']
    pages = [first['text']]
    cursor = first['next_position']
    error = (await read(view='section', position=cursor))[0]
    assert 'repeat the original section selector' in error
    assert 'section' in error and 'heading_offset + expected_revision' in error
    for change in [dict(path='wiki/other.md'), dict(view='raw'), dict(heading_offset=1),
                   dict(offset=offset), dict(offset=offset + len(b'  ### Same\r\n') + 1),
                   dict(offset=offset + len(target) + 1)]:
        assert (await read(**args, position=cursor | change))[0].startswith('Error:')
    while not first['complete']:
        first = json.loads((await read(**args, position=first['next_position']))[0])
        pages.append(first['text'])
        assert not first['whole']
    assert ''.join(pages).encode() == target
    assert (await read(view='section', heading_offset=raw.index(b'## Ghost'), expected_revision=rev))[0].startswith('Error:')
    (tmp_vault_with_taxonomy / PATH).write_bytes(raw + b'\nchanged')
    assert (await read(**args, position=cursor))[0].startswith('Error:')


async def test_bom_outline_and_raw_preserve_bytes(initialized_server, tmp_vault_with_taxonomy):
    raw = b'\xef\xbb\xbf---\r\ntitle: Read\r\ngist: Example\r\n---\r\n## Real\r\ntext\r\n```\r\n## Fake\r\n```\r\n'
    seed(tmp_vault_with_taxonomy, raw)
    outline = json.loads((await read(view='outline'))[0])
    assert [(item['name'], item['heading_offset']) for item in outline['entries']] == [('Real', raw.index(b'## Real'))]
    section = json.loads((await read(view='section', heading_offset=raw.index(b'## Real'), expected_revision=outline['revision']))[0])
    assert section['text'].startswith('## Real\r\n')
    original = json.loads((await read(view='raw'))[0])
    assert original['text'].encode('utf-8') == raw
    assert (tmp_vault_with_taxonomy / PATH).read_bytes() == raw


async def test_legacy_read_and_bootstrap_pairing(initialized_server, tmp_vault_with_taxonomy):
    prefix = b'---\ntitle: Sample\ngist: Example\n---\n'
    seed(tmp_vault_with_taxonomy, prefix + b'Body')
    text, size = await read()
    assert text == '# Sample\ntype: wiki | scope: global | tags: \n\nBody'
    seed(tmp_vault_with_taxonomy, prefix + b'Body' + b'x' * (LIMIT - size))
    assert (await read())[1] == LIMIT
    seed(tmp_vault_with_taxonomy, prefix + b'Body' + b'x' * (LIMIT - size + 1))
    assert (await read())[0].startswith('Error: READ_TOO_LARGE')
    (tmp_vault_with_taxonomy / 'wiki/dir.md').mkdir()
    for path in ('../outside.md', 'log.md', '.hidden.md', 'wiki/dir.md', 'area/files/example.md'):
        assert (await read(path=path, view='raw'))[0].startswith('Error:')



async def test_headingless_bootstrap_reads_raw_without_recovery(initialized_server, tmp_vault_with_taxonomy):
    path = 'projects/sample.md'
    paragraph = 'Distinctive starting paragraph.'
    source = f'---\ntitle: Sample\ntype: project\ngist: Example\n---\n\n{paragraph}\n'.encode() + b'x' * 40000
    seed(tmp_vault_with_taxonomy, source, path)
    calls = []

    async def call_view(**kwargs):
        calls.append((path, kwargs.get('view')))
        return (await read(path=path, **kwargs))[0]

    assert (await call_view()).startswith('Error: READ_TOO_LARGE')
    outline = json.loads(await call_view(view='outline'))
    assert outline['entries'] == [] and outline['complete']
    skill = (Path(__file__).resolve().parents[1] / 'skills/brain-init/SKILL.md').read_text(encoding='utf-8')
    guidance = skill.split('Error: READ_TOO_LARGE', 1)[1].split('### Step 4.5', 1)[0]
    assert 'view=raw' in guidance and 'Do not run recovery' in guidance
    first = json.loads(await call_view(view='raw'))
    assert paragraph in first['text'] and 'type: project' in first['text'] and not first['complete']
    assert source.startswith(first['text'].encode())
    assert calls == [(path, None), (path, 'outline'), (path, 'raw')]


@pytest.mark.parametrize('empty', [b'###', b'   ###   ', b'### ###'])
async def test_empty_atx_ends_read_and_append_range(initialized_server, tmp_vault_with_taxonomy, empty, monkeypatch):
    monkeypatch.setattr(server._search, 'index_note', lambda *_: None)
    parent = b'## Parent\nP\n'
    rest = empty + b'\nCHILD_ONLY\n## Next\nN\n'
    source = b'---\ntitle: Sample\ngist: Example\n---\n' + parent + rest
    seed(tmp_vault_with_taxonomy, source)
    result = json.loads((await read(view='section', section='Parent'))[0])
    assert result['text'].encode() == parent
    assert (await read(view='section', section=' '))[0].startswith('Error:')
    reply = await server.call_tool('brain_append', dict(path=PATH, section='Parent', content='INSERT'))
    assert reply[0].text.startswith('Appended:') or reply[0].text.startswith('Appended to')
    updated = (tmp_vault_with_taxonomy / PATH).read_bytes()
    assert updated.endswith(rest) and updated.index(b'INSERT') < updated.index(rest)

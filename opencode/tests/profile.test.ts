import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { parseConfig } from '../install/config-edit.ts';
import { resolve } from 'node:path';
import { brainLaunch, PORTABLE_SERVER } from '../install/profile.ts';

test('the exact isolated portable MCP launcher is accepted without allowing arbitrary flags', () => {
  const pythonExe = resolve('synthetic', 'python.exe'), vault = resolve('synthetic', 'vault');
  const inspect = (command: string[]) => brainLaunch({ name: 'brain', path: ['mcp', 'servers', 'brain'], value: { type: 'local', command } }, { pythonExe, vault });
  const args = ['-c', PORTABLE_SERVER, 'serve', '--vault', vault];
  assert.deepEqual(inspect([pythonExe, ...args]), { pythonExe, vault });
  assert.deepEqual(inspect([pythonExe, '-I', ...args]), { pythonExe, vault });
  for (const flags of [['-E'], ['-I', '-I'], ['-I', '-E'], ['-I', '-m'], ['-Ic']]) {
    assert.throws(() => inspect([pythonExe, ...flags, ...args]), /conflict/);
  }
  assert.throws(() => inspect([pythonExe, '-I', ...args, '--unexpected']), /conflict/);
});

const vectors = JSON.parse(readFileSync(new URL('../../tests/opencode/profile-vectors.json', import.meta.url), 'utf8'));

// Dynamic import keeps the existing parser regression runnable in RED.
test('reads legacy and native profiles without losing original key paths', async () => {
  const { profileView, brainServer } = await import('../install/profile.ts');
  for (const { config, mcpPath, skillsPath, pluginPath } of vectors.profiles) {
    const view = profileView(config);
    assert.deepEqual(brainServer(view)?.path, mcpPath);
    assert.deepEqual(view.skills[0]?.path, skillsPath);
    assert.deepEqual(view.plugins[0]?.path, pluginPath);
    assert.equal(view.plugins[0]?.spec, 'fixture-plugin');
  }
  assert.deepEqual(profileView(vectors.profiles[0].config).servers.map(entry => entry.name), ['timeout', 'servers', 'brain']);
  for (const config of [
    { mcp: { servers: { type: 'local', command: ['other'], brain: {} } } },
    { mcp: { brain: {}, servers: { brain: {} } } },
    { mcp: { Brain: {} } },
    { mcp: { 'symbiosis_brain': { type: 'local', command: ['other'] } } },
    { mcp: { alias: vectors.profiles[0].config.mcp.brain } },
    { mcp: { brain: {}, 'symbiosis-brain': {} } },
  ]) assert.throws(() => brainServer(profileView(config)), /conflict/);
});

test('canonical JSON and raw command bytes agree with the shared vectors', async () => {
  const { canonicalJson, bindingHash, configBindingHash } = await import('../install/profile.ts');
  for (const { json, utf8, sha256 } of vectors.canonical) {
    assert.equal(canonicalJson(JSON.parse(json)), utf8);
    assert.equal(configBindingHash(`{"value":${json}}`, ['value']), sha256);
  }
  for (const json of vectors.invalidCanonical) assert.throws(() => configBindingHash(`{"value":${json}}`, ['value']));
  for (const value of [undefined, 1n, -0, Infinity, NaN, 0.1, new Date(), new Array(1), { a: undefined }, { [Symbol()]: 'x' }]) {
    assert.throws(() => canonicalJson(value));
  }
  const bytes = Buffer.from(vectors.command.hex, 'hex');
  assert.equal(bytes.toString('utf8'), vectors.command.utf8);
  assert.equal(bindingHash(bytes), vectors.command.sha256);
  assert.notEqual(bindingHash(Buffer.from(vectors.command.utf8.replace('\r', ''))), vectors.command.sha256);
  assert.equal(bindingHash(bytes), createHash('sha256').update(bytes).digest('hex'));
});

test('rejects duplicate JSONC keys at any depth before using the profile', () => {
  for (const text of [
    '{"mcp": {}, "mcp": {}}',
    '{"mcp": {"servers": {"brain": {}, "brain": {}}}}',
    '{"x": [{"a": 1, "\\u0061": 2}]}',
  ]) assert.throws(() => parseConfig(text), /duplicate/i);
  assert.deepEqual(parseConfig('{"a": {"x": 1}, "b": {"x": 2}}'), { a: { x: 1 }, b: { x: 2 } });
});

import { createHash, randomUUID } from 'node:crypto';
import { lstat, readFile, readdir, realpath, stat } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { dirname, isAbsolute, join, parse, relative, resolve, sep } from 'node:path';
import { homedir } from 'node:os';
import { renderCommands } from './commands.mjs';
import { applyJsonChange, changeFromCurrent, hasJsonChangeCommentDrift, isJsonChangeAtBefore, validateHostConfig } from './config-edit.mjs';
import { defaultLegacyRoots, inspectProjectLegacy, planMigration } from './migration.mjs';
import { acquireInstallLock, hashText, readOptional } from './ownership.mjs';
import { ADAPTER_OWNER, PORTABLE_SERVER, bindingHash, brainLaunch, brainServer, configBindingHash, literalPath, modulePath, pluginEntry, profileView, record, sameLogicalPath } from './profile.mjs';
import { isDeepStrictEqual } from 'node:util';
export function portableMcpCommand(pythonExe, vault) {
    return [pythonExe, '-c', PORTABLE_SERVER, 'serve', '--vault', vault];
}
export function installInputFromResources(input, resources) {
    return { ...input, pythonExe: resources.pythonExe, packageDir: resources.packageDir, skillsDir: resources.skillsDir, mcpCommand: [...resources.mcpCommand] };
}
async function validateRuntimeResources(input) {
    for (const required of [input.configDir, input.artifactDir, input.packageDir, input.skillsDir, input.vault]) {
        await validatePhysicalPath(required);
        const info = await stat(required).catch(() => undefined);
        if (!info?.isDirectory())
            throw new Error(`resource-directory-missing:${required}`);
    }
    const serverPath = resolve(input.artifactDir, 'server.ts');
    const tuiPath = resolve(input.artifactDir, 'tui.tsx');
    await Promise.all([validatePhysicalPath(serverPath), validatePhysicalPath(tuiPath)]);
    const moduleContents = [];
    for (const modulePath of [serverPath, tuiPath]) {
        const info = await stat(modulePath).catch(() => undefined);
        if (!info?.isFile() || info.size === 0)
            throw new Error(`adapter-module-missing:${modulePath}`);
        moduleContents.push(await readFile(modulePath, 'utf8'));
    }
    if (!moduleContents[0].includes('createServerPlugin') || !moduleContents[0].includes('export default plugin')
        || !moduleContents[1].includes('TuiPluginModule') || !moduleContents[1].includes('export default plugin'))
        throw new Error('adapter-module-interface-invalid');
    for (const name of ['brain-init', 'brain-save']) {
        const skill = await stat(join(input.skillsDir, name, 'SKILL.md')).catch(() => undefined);
        if (!skill?.isFile() || skill.size === 0)
            throw new Error(`canonical-skill-missing:${name}`);
    }
    const code = 'import ast,importlib.util,json,sys; from pathlib import Path; from importlib.resources import files; p=Path(str(files("symbiosis_brain"))).resolve(); s=importlib.util.find_spec("symbiosis_brain.install_cli"); ok=bool(s and s.origin and any(isinstance(n,ast.FunctionDef) and n.name=="main" for n in ast.parse(Path(s.origin).read_text(encoding="utf-8")).body)); print(json.dumps({"python":str(Path(sys.executable).resolve()),"package":str(p),"skills":str((p/"skills" if (p/"skills").is_dir() else p.parent.parent/"skills").resolve()),"entry":ok}))';
    const probe = spawnSync(input.pythonExe, ['-c', code], { encoding: 'utf8', windowsHide: true, timeout: 10_000, maxBuffer: 64 * 1024 });
    if (probe.error || probe.status !== 0)
        throw new Error('python-package-resource-probe-failed');
    let actual;
    try {
        actual = JSON.parse(probe.stdout);
    }
    catch {
        throw new Error('python-package-resource-probe-invalid');
    }
    const samePath = async (left, right) => {
        if (!left)
            return false;
        const [actualPath, expectedPath] = await Promise.all([realpath(left), realpath(right)]);
        return actualPath === expectedPath;
    };
    const mismatches = [!(await samePath(actual.python, input.pythonExe)) && 'python', !(await samePath(actual.package, input.packageDir)) && 'package',
        !(await samePath(actual.skills, input.skillsDir)) && 'skills', actual.entry !== true && 'entry'].filter(Boolean);
    if (mismatches.length)
        throw new Error(`python-package-resources-mismatch:${mismatches.join(',')}`);
    return { serverPath, serverSha256: createHash('sha256').update(moduleContents[0]).digest('hex'),
        tuiPath, tuiSha256: createHash('sha256').update(moduleContents[1]).digest('hex') };
}
const ownDir = '.symbiosis-brain-install';
const SERVER_OWNER = `${ADAPTER_OWNER}:server`;
const TUI_OWNER = `${ADAPTER_OWNER}:tui`;
const SKILLS_OWNER = `${ADAPTER_OWNER}:skills`;
const MCP_OWNER = `${ADAPTER_OWNER}:mcp`;
const configNames = ['opencode.jsonc', 'opencode.json'];
const commandNames = ['brain-init', 'brain-save', 'brain-sync'];
const brainSkillNames = new Set(['brain-init', 'brain-save']);
async function validatePhysicalPath(path) {
    const absolute = resolve(path);
    const root = parse(absolute).root;
    let current = root;
    const parts = absolute.slice(root.length).split(sep).filter(Boolean);
    for (const [index, part] of parts.entries()) {
        current = join(current, part);
        let info;
        try {
            info = await lstat(current);
        }
        catch (error) {
            if (error.code === 'ENOENT')
                break;
            throw error;
        }
        if (info.isSymbolicLink())
            throw new Error(`installer-path-reparse:${current}`);
        if (index < parts.length - 1 && !info.isDirectory())
            throw new Error(`installer-path-not-directory:${current}`);
    }
}
async function runtimeIdentity(pythonExe, vault) {
    if (!literalPath(pythonExe) || !literalPath(vault))
        throw new Error('runtime-path-conflict');
    await validatePhysicalPath(dirname(pythonExe)); // The executable itself can be a venv symlink.
    await validatePhysicalPath(vault);
    const [pythonRealpath, physicalVault] = await Promise.all([realpath(pythonExe), realpath(vault)]);
    if (!(await stat(pythonRealpath)).isFile() || !(await stat(physicalVault)).isDirectory())
        throw new Error('runtime-path-conflict');
    return { pythonRealpath, vault: resolve(vault), vaultRealpath: physicalVault };
}
function validateOperation(value) {
    if (!value || typeof value !== 'object')
        throw new Error('ownership-operation-invalid');
    const operation = value;
    if (typeof operation.target !== 'string' || !isAbsolute(operation.target) || (operation.kind !== 'file' && operation.kind !== 'json')
        || (operation.before !== null && typeof operation.before !== 'string') || (operation.after !== null && typeof operation.after !== 'string')
        || !['pending', 'writing', 'done', 'reversing', 'reversed'].includes(operation.progress ?? '')
        || (operation.kind === 'json' && (!Array.isArray(operation.path) || operation.path.length === 0 || operation.path.some((part) => typeof part !== 'string' && typeof part !== 'number')))
        || (operation.backup !== undefined && typeof operation.backup !== 'string')
        || (operation.identity !== undefined && typeof operation.identity !== 'string')
        || (operation.beforeIdentity !== undefined && typeof operation.beforeIdentity !== 'string')
        || (operation.afterIdentity !== undefined && typeof operation.afterIdentity !== 'string')
        || (operation.ownershipId !== undefined && typeof operation.ownershipId !== 'string'))
        throw new Error('ownership-operation-invalid');
    return operation;
}
function validateJournal(value) {
    if (!value || typeof value !== 'object')
        throw new Error('ownership-journal-invalid');
    const journal = value;
    if (journal.schema !== 1 || typeof journal.transactionId !== 'string' || typeof journal.root !== 'string'
        || !['prepared', 'applying', 'committed', 'conflict'].includes(journal.phase ?? '') || !Array.isArray(journal.operations)
        || typeof journal.artifacts?.serverPath !== 'string' || typeof journal.artifacts?.serverSha256 !== 'string'
        || typeof journal.artifacts?.tuiPath !== 'string' || typeof journal.artifacts?.tuiSha256 !== 'string'
        || !Array.isArray(journal.reversedTargets) || journal.reversedTargets.some((target) => typeof target !== 'string')
        || !Array.isArray(journal.targetManifest) || journal.targetManifest.some((target) => typeof target !== 'string')
        || typeof journal.pythonExe !== 'string' || typeof journal.packageDir !== 'string' || !isAbsolute(journal.packageDir)
        || typeof journal.updatedAt !== 'string')
        throw new Error('ownership-journal-invalid');
    const operations = journal.operations.map(validateOperation);
    validateOperationPaths(journal.root, operations);
    const targets = [...new Set(operations.map((operation) => resolve(operation.target)))].sort();
    if (JSON.stringify(targets) !== JSON.stringify([...journal.targetManifest].map((target) => resolve(target)).sort()))
        throw new Error('ownership-target-manifest-invalid');
    return { ...journal, operations };
}
function validateReceipt(value) {
    if (!value || typeof value !== 'object')
        throw new Error('ownership-receipt-invalid');
    const receipt = value;
    if (receipt.schema !== 1 || typeof receipt.transactionId !== 'string' || typeof receipt.root !== 'string'
        || typeof receipt.pythonExe !== 'string' || typeof receipt.artifacts?.serverPath !== 'string' || typeof receipt.artifacts?.serverSha256 !== 'string'
        || typeof receipt.artifacts?.tuiPath !== 'string' || typeof receipt.artifacts?.tuiSha256 !== 'string'
        || typeof receipt.journal !== 'string' || typeof receipt.installedAt !== 'string' || !Array.isArray(receipt.operations)
        || typeof receipt.packageDir !== 'string' || !isAbsolute(receipt.packageDir)
        || !Array.isArray(receipt.targetManifest) || receipt.targetManifest.some((target) => typeof target !== 'string'))
        throw new Error('ownership-receipt-invalid');
    const operations = receipt.operations.map(validateOperation);
    validateOperationPaths(receipt.root, operations);
    if (!sameLogicalPath(receipt.journal, resolve(receipt.root, ownDir, 'journal.json')))
        throw new Error('ownership-receipt-location-invalid');
    const targets = [...new Set(operations.map((operation) => resolve(operation.target)))].sort();
    if (JSON.stringify(targets) !== JSON.stringify([...receipt.targetManifest].map((target) => resolve(target)).sort()))
        throw new Error('ownership-target-manifest-invalid');
    const { externalBindings, runtimeIdentity: identity } = receipt;
    if ((externalBindings === undefined) !== (identity === undefined)
        || (identity !== undefined && (!literalPath(identity.pythonRealpath) || !literalPath(identity.vault) || !literalPath(identity.vaultRealpath)))
        || (externalBindings !== undefined && (!Array.isArray(externalBindings) || externalBindings.some(binding => !validExternalBinding(binding, receipt.root)))))
        throw new Error('ownership-external-bindings-invalid');
    return { ...receipt, operations };
}
function validateOperationPaths(root, operations) {
    const backups = resolve(root, ownDir, 'backups');
    for (const operation of operations) {
        if (!isAbsolute(operation.target))
            throw new Error('ownership-target-path-invalid');
        if (operation.backup) {
            const path = resolve(operation.backup);
            const rel = relative(backups, path);
            if (!rel || rel === '..' || rel.startsWith(`..${sep}`) || isAbsolute(rel))
                throw new Error('ownership-backup-path-invalid');
        }
    }
}
async function validateReceiptFilesystem(receipt) {
    await validateInstallState(receipt.root);
    await validatePhysicalPath(receipt.packageDir);
    for (const target of receipt.targetManifest)
        await validatePhysicalPath(target);
    for (const operation of receipt.operations)
        if (operation.backup)
            await validatePhysicalPath(operation.backup);
}
function validateJournalLocation(journalPath, journal) {
    const expected = resolve(journal.root, ownDir, 'journal.json');
    if (!sameLogicalPath(journalPath, expected)
        || resolve(journal.root) !== journal.root)
        throw new Error('ownership-journal-location-invalid');
}
async function validateInstallState(root) {
    const state = join(root, ownDir);
    for (const path of [root, state, join(state, 'lock'), join(state, 'journal.json'), join(state, 'receipt.json'), join(state, 'backups')])
        await validatePhysicalPath(path);
}
async function duplicateSkillDiagnostics(canonicalDir) {
    const diagnostics = [];
    let canonical = [];
    try {
        canonical = await readdir(canonicalDir);
    }
    catch {
        diagnostics.push('canonical-skills-directory-missing');
    }
    for (const clientDir of [join(homedir(), '.claude', 'skills'), join(homedir(), '.agents', 'skills')]) {
        let entries;
        try {
            entries = await readdir(clientDir);
        }
        catch {
            continue;
        }
        for (const name of entries) {
            if (!brainSkillNames.has(name) || !canonical.includes(name))
                continue;
            const external = await realpath(join(clientDir, name)).catch(() => undefined);
            const packaged = await realpath(join(canonicalDir, name)).catch(() => undefined);
            const normalize = (path) => process.platform === 'win32' ? path.toLocaleLowerCase() : path;
            if (external && packaged && normalize(external) === normalize(packaged))
                continue;
            diagnostics.push(`skill-precedence-unknown:${name}`);
        }
    }
    return [...new Set(diagnostics)];
}
function joinConfig(...parts) { return join(...parts); }
function jsonOperation(target, text, change, ownershipId) {
    return { target, kind: 'json', baseContent: text, before: hashText(text), after: null, path: change.path, identity: change.identity,
        beforeIdentity: change.beforeIdentity, afterIdentity: change.afterIdentity,
        ...(ownershipId ? { ownershipId } : {}), beforeValue: change.before, afterValue: change.after, progress: 'pending' };
}
function operationChange(operation) {
    return { path: operation.path, before: operation.beforeValue, after: operation.afterValue,
        ...(operation.identity ? { identity: operation.identity } : {}),
        ...(operation.beforeIdentity ? { beforeIdentity: operation.beforeIdentity } : {}),
        ...(operation.afterIdentity ? { afterIdentity: operation.afterIdentity } : {}) };
}
function isOwnedEmptyJson(text) {
    return text !== null && /^\s*\{\s*\}\s*$/.test(text);
}
function containsJsoncComment(text) {
    for (let index = 0; index < text.length; index++) {
        if (text[index] === '"') {
            index++;
            while (index < text.length) {
                if (text[index] === '\\') {
                    index += 2;
                    continue;
                }
                if (text[index] === '"')
                    break;
                index++;
            }
        }
        else if (text[index] === '/' && (text[index + 1] === '/' || text[index + 1] === '*'))
            return true;
    }
    return false;
}
function ensureChanges(text, target, desired, operations) {
    let current = text;
    for (const item of desired) {
        const change = changeFromCurrent(current, item.path, item.value, item.identity, item.afterIdentity);
        if (JSON.stringify(change.before) === JSON.stringify(change.after))
            continue;
        const operation = jsonOperation(target, current, change, item.ownershipId);
        operations.push(operation);
        current = applyJsonChange(current, change, 'forward');
        operation.after = hashText(current);
        operation.afterContent = current;
    }
    return current;
}
function addJsonChanges(target, current, operations, desired, backupRoot) {
    const previousCount = operations.length;
    ensureChanges(current, target, desired, operations);
    if (operations.length > previousCount) {
        const backup = join(backupRoot, `${randomUUID()}.bak`);
        for (const operation of operations.slice(previousCount)) {
            operation.backup = backup;
            operation.backupContent = current;
            operation.baseContent = current;
        }
    }
}
function opFile(target, before, after, backup) {
    return { target, kind: 'file', before, after, ...(backup ? { backup } : {}), progress: 'pending' };
}
function ownershipKey(operation) {
    if (operation.kind === 'json' && operation.ownershipId)
        return `json:${resolve(operation.target)}:owner:${operation.ownershipId}`;
    const identity = operation.identity ?? JSON.stringify(operation.path ?? []);
    return `${operation.kind}:${resolve(operation.target)}:${identity}`;
}
function mergeOwnership(prior, current) {
    const merged = new Map(prior.map((operation) => [ownershipKey(operation), structuredClone(operation)]));
    for (const operation of current) {
        const key = ownershipKey(operation);
        const old = merged.get(key);
        if (old) {
            if (operation.kind === 'file') {
                merged.set(key, { ...operation, before: old.before, backup: old.backup ?? operation.backup, backupContent: old.backupContent ?? operation.backupContent });
            }
            else {
                merged.set(key, { ...operation, baseContent: old.baseContent, afterContent: operation.afterContent ?? old.afterContent, before: old.before, beforeValue: old.beforeValue,
                    beforeIdentity: old.beforeIdentity ?? old.identity, backup: old.backup ?? operation.backup,
                    backupContent: old.backupContent ?? operation.backupContent });
            }
        }
        else
            merged.set(key, structuredClone(operation));
    }
    return [...merged.values()];
}
async function verifyOwnedState(operations) {
    const groups = new Map();
    for (const operation of operations)
        groups.set(operation.target, [...(groups.get(operation.target) ?? []), operation]);
    for (const group of groups.values()) {
        if ((await reverseTarget(group, await readOptional(group[0].target))).status === 'conflict') {
            const kind = group.some((operation) => operation.kind === 'json') ? 'config' : 'file';
            throw new Error(`owned-${kind}-conflict:${group[0].target}`);
        }
    }
}
async function recoverConditionalTargets(operations, pythonExe, lease) {
    for (const target of new Set(operations.map((operation) => operation.target))) {
        await lease.recover(target, pythonExe);
    }
}
async function saveLockedJournal(path, journal, release) {
    release.assertHeld();
    journal.updatedAt = new Date().toISOString();
    await release.write(path, `${JSON.stringify(journal, null, 2)}\n`);
}
async function readRegular(path) {
    await validatePhysicalPath(path);
    const info = await lstat(path).catch(error => { if (error.code !== 'ENOENT')
        throw error; });
    if (!info)
        return null;
    if (!info.isFile() || info.nlink !== 1 || parse(await realpath(path)).base !== parse(path).base)
        throw new Error('profile-file-path-conflict');
    return readFile(path);
}
const text = (bytes) => new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
async function readProfile(root) {
    const files = await Promise.all(configNames.map(async (name) => {
        const path = join(root, name);
        const bytes = await readRegular(path);
        return { path, text: bytes === null ? null : text(bytes) };
    }));
    const existing = files.filter(file => file.text !== null);
    if (existing.length > 1)
        throw new Error('profile-dual-file-conflict');
    return existing[0] ?? files[0];
}
function validExternalBinding(value, root) {
    const binding = record(value);
    if (!binding || !literalPath(binding.target) || typeof binding.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(binding.sha256)
        || !Array.isArray(binding.path))
        return false;
    const { path, target } = binding;
    if (binding.kind === 'command')
        return path.length === 0 && commandNames.some(name => ['command', 'commands'].some(dir => target === join(root, dir, `${name}.md`)));
    if (!configNames.some(name => target === join(root, name)))
        return false;
    if (binding.kind === 'mcp')
        return path[0] === 'mcp' && (path.length === 2 || (path.length === 3 && path[1] === 'servers'))
            && ['brain', 'symbiosis-brain'].includes(path.at(-1));
    return binding.kind === 'skills' && path[0] === 'skills' && (path.length === 2 || (path.length === 3 && path[1] === 'paths'))
        && Number.isSafeInteger(path.at(-1)) && path.at(-1) >= 0;
}
async function matchingSkill(view, root, expected) {
    const matches = [];
    for (const skill of view.skills) {
        const candidate = resolve(root, skill.value);
        if (sameLogicalPath(skill.value, expected))
            matches.push(skill);
        else if (candidate.toLowerCase() === expected.toLowerCase()
            || (literalPath(candidate) && await realpath(candidate).catch(() => undefined) === expected))
            throw new Error('skills-path-alias-conflict');
    }
    if (matches.length > 1)
        throw new Error('skills-duplicate-path-conflict');
    return matches[0];
}
async function commandFiles(root, config) {
    const names = commandNames;
    for (const key of ['command', 'commands']) {
        if (Object.keys(record(config[key]) ?? {}).some(name => names.includes(name.toLowerCase())))
            throw new Error('profile-inline-command-conflict');
    }
    const found = new Map();
    for (const dir of ['command', 'commands']) {
        const directory = join(root, dir);
        await validatePhysicalPath(directory);
        const entries = await readdir(directory).catch(error => { if (error.code === 'ENOENT')
            return null; throw error; });
        if (!entries)
            continue;
        if (parse(await realpath(directory)).base !== dir)
            throw new Error('profile-command-directory-alias-conflict');
        for (const name of commandNames) {
            const file = `${name}.md`;
            const matching = entries.filter(entry => entry.toLowerCase() === file);
            if (!matching.length)
                continue;
            if (matching.length !== 1 || matching[0] !== file || found.has(name))
                throw new Error('profile-command-collision-conflict');
            const target = join(directory, file);
            const bytes = await readRegular(target);
            if (!bytes)
                throw new Error('profile-command-changed-conflict');
            found.set(name, { target, bytes });
        }
    }
    return found;
}
async function ownedPlugin(view, { target, root, module, owner, prior }) {
    const previous = prior.filter(op => op.kind === 'json' && op.target === target && op.ownershipId === owner);
    if (!previous.length && owner === SERVER_OWNER)
        previous.push(...prior.filter(op => op.kind === 'json' && op.target === target
            && isDeepStrictEqual(op.path, ['plugin']) && op.beforeValue === undefined && Array.isArray(op.afterValue) && op.afterValue.length === 1));
    if (previous.length > 1)
        throw new Error('plugin-ownership-conflict');
    const proof = previous[0];
    const historical = proof && proof.path?.length === 1;
    const expected = proof && pluginEntry(historical ? proof.afterValue[0] : proof.afterValue, historical ? ['plugin', 0] : proof.path);
    const contenders = [];
    for (const entry of view.plugins) {
        const path = modulePath(entry.spec, root);
        const physical = path && literalPath(path) ? await realpath(path).catch(() => undefined) : undefined;
        if (entry.options?.adapterId === ADAPTER_OWNER || entry.spec === module || entry.spec === expected?.spec
            || [path, physical].some(value => value && [module, join(module, owner === SERVER_OWNER ? 'server.ts' : 'tui.tsx')].some(alias => value.toLowerCase() === alias.toLowerCase())))
            contenders.push(entry);
    }
    const existing = contenders[0];
    if (contenders.length > 1 || (expected && (!existing || existing.path[0] !== expected.path[0] || !isDeepStrictEqual(existing.value, expected.value)))
        || (existing && !expected))
        throw new Error('plugin-ownership-conflict');
    return existing;
}
async function pluginEdits(config, context) {
    const view = profileView(config);
    const existing = await ownedPlugin(view, context);
    const { module, owner } = context;
    const key = String(existing?.path[0] ?? view.pluginKey);
    const value = key === 'plugins' ? { package: module, options: context.options } : [module, context.options];
    const edits = [...(context.removals ?? [])];
    if (!Array.isArray(config[key]))
        edits.push({ path: [key], value: [] });
    const entries = Array.isArray(config[key]) ? config[key] : [];
    edits.push({ path: existing?.path ?? [key, entries.length], value,
        identity: existing?.spec ?? module, afterIdentity: module, ownershipId: owner });
    return edits;
}
function configBinding(kind, target, path, source) {
    try {
        return { kind, target, path, sha256: configBindingHash(source, path) };
    }
    catch {
        throw new Error(`external-binding-conflict:${kind}`);
    }
}
function bindingListEqual(left, right) {
    return left.length === right.length && left.every(binding => right.some(other => isDeepStrictEqual(binding, other)));
}
async function verifyIntegration(root, target, source, owned, expected, runtime, planned = []) {
    const config = validateHostConfig(source);
    const view = profileView(config);
    const mcp = brainServer(view);
    const skills = await matchingSkill(view, root, runtime.skillsDir);
    const verified = [];
    if (!mcp)
        throw new Error('external-binding-conflict:mcp');
    brainLaunch(mcp, runtime);
    const server = await ownedPlugin(view, { target, root, module: resolve(runtime.artifactDir), owner: SERVER_OWNER, prior: owned });
    if (!server?.options || server.spec !== resolve(runtime.artifactDir) || server.options.adapterId !== ADAPTER_OWNER || server.options.enabled !== true || server.options.mcpServer !== mcp.name
        || !sameLogicalPath(server.options.python, runtime.pythonExe) || !sameLogicalPath(server.options.tools, runtime.packageDir)
        || !sameLogicalPath(server.options.vault, runtime.vault))
        throw new Error('plugin-runtime-binding-conflict');
    if (!skills)
        throw new Error('external-binding-conflict:skills');
    await validatePhysicalPath(runtime.skillsDir);
    if (!(await stat(runtime.skillsDir)).isDirectory())
        throw new Error('external-binding-conflict:skills');
    for (const [kind, entry, owner] of [['mcp', mcp, MCP_OWNER], ['skills', skills, SKILLS_OWNER]]) {
        const proof = owned.filter(op => op.kind === 'json' && op.ownershipId === owner);
        if (!proof.length)
            verified.push(configBinding(kind, target, entry.path, source));
        else if (proof.length !== 1 || proof[0].target !== target || !isDeepStrictEqual(proof[0].afterValue, entry.value)
            || (kind === 'mcp' && !isDeepStrictEqual(proof[0].path, entry.path)))
            throw new Error(`external-binding-conflict:${kind}`);
    }
    const files = await commandFiles(root, config);
    for (const name of commandNames) {
        const targets = ['command', 'commands'].map(dir => join(root, dir, `${name}.md`));
        const proof = owned.filter(op => op.kind === 'file' && targets.includes(op.target));
        const actual = files.get(name);
        if (proof.length) {
            const pending = planned.find(op => op.kind === 'file' && op.target === proof[0].target);
            const content = pending ? pending.before : proof[0].after;
            if (proof.length > 1 || (actual && actual.target !== proof[0].target))
                throw new Error('profile-command-collision-conflict');
            if (content === null ? actual !== undefined : !actual?.bytes.equals(Buffer.from(content)))
                throw new Error('owned-command-conflict');
        }
        else {
            if (!actual)
                throw new Error('external-binding-conflict:command');
            verified.push({ kind: 'command', path: [], target: actual.target, sha256: bindingHash(actual.bytes) });
        }
    }
    if (!bindingListEqual(verified, expected))
        throw new Error('external-binding-changed-conflict');
}
async function verifyReceiptIntegration(receipt) {
    if (!receipt.externalBindings || !receipt.runtimeIdentity)
        return; // Pre-0.8.1 receipts have no external proof.
    const identity = await runtimeIdentity(receipt.pythonExe, receipt.runtimeIdentity.vault);
    if (!isDeepStrictEqual(identity, receipt.runtimeIdentity))
        throw new Error('runtime-path-changed-conflict');
    const profile = await readProfile(receipt.root);
    if (profile.text === null)
        throw new Error('external-binding-conflict:profile');
    const skills = join(receipt.packageDir, 'skills');
    const skillsDir = (await stat(skills).catch(() => undefined))?.isDirectory() ? skills : resolve(receipt.packageDir, '..', '..', 'skills');
    await verifyIntegration(receipt.root, profile.path, profile.text, receipt.operations, receipt.externalBindings, { pythonExe: receipt.pythonExe, packageDir: receipt.packageDir, vault: identity.vault, skillsDir, artifactDir: dirname(receipt.artifacts.serverPath) });
}
export async function planInstall(input) {
    if (!input.configDir || !input.artifactDir || !input.pythonExe || !input.vault || !input.packageDir || !input.skillsDir || !input.mcpCommand?.length)
        throw new Error('invalid-install-input');
    if (JSON.stringify(input.mcpCommand) !== JSON.stringify(portableMcpCommand(input.pythonExe, input.vault)))
        throw new Error('unverified-brain-mcp-command');
    const artifacts = await validateRuntimeResources(input);
    const root = resolve(input.configDir);
    const state = join(root, ownDir);
    const journalPath = join(state, 'journal.json');
    await validateInstallState(root);
    if (await readOptional(journalPath)) {
        const recovery = await recoverInstall(journalPath);
        if (recovery.status === 'conflict')
            throw new Error(`unfinished-install-conflict:${recovery.conflicts.join(',')}`);
    }
    const operations = [];
    const diagnostics = [];
    const backupRoot = join(state, 'backups');
    const ownedTargets = new Map();
    const identity = await runtimeIdentity(input.pythonExe, input.vault);
    let priorOperations = [];
    let baseReceiptTransactionId = null;
    const priorReceiptText = await readOptional(join(state, 'receipt.json'));
    if (priorReceiptText) {
        const priorReceipt = validateReceipt(JSON.parse(priorReceiptText));
        if (!sameLogicalPath(priorReceipt.root, root) || !sameLogicalPath(priorReceipt.journal, journalPath))
            throw new Error('ownership-receipt-location-invalid');
        await validateReceiptFilesystem(priorReceipt);
        await verifyReceiptIntegration(priorReceipt);
        baseReceiptTransactionId = priorReceipt.transactionId;
        priorOperations = priorReceipt.operations;
        for (const operation of priorOperations)
            if (operation.kind === 'file')
                ownedTargets.set(operation.target, operation.after);
    }
    const profile = await readProfile(root);
    const configPath = profile.path;
    const configText = profile.text ?? '{}\n';
    if (profile.text === null)
        operations.push(opFile(configPath, null, configText));
    const config = validateHostConfig(configText);
    const view = profileView(config);
    const externalBindings = [];
    const migrationPlan = await planMigration({
        roots: [...defaultLegacyRoots(root, input.projectRoot ?? process.cwd()), ...(input.migration?.roots ?? [])],
        backupDir: join(state, 'backups'), decisions: input.migration?.decisions ?? {},
    });
    if (input.releaseRepair && migrationPlan.items.length)
        throw new Error('release-repair-needs-legacy-review');
    const pluginModule = resolve(input.artifactDir);
    const existing = brainServer(view);
    const ownedMcp = priorOperations.filter(op => op.kind === 'json' && op.ownershipId === MCP_OWNER);
    if (ownedMcp.length > 1 || (ownedMcp[0] && (!existing || ownedMcp[0].target !== configPath
        || !isDeepStrictEqual(ownedMcp[0].path, existing.path) || !isDeepStrictEqual(ownedMcp[0].afterValue, existing.value))))
        throw new Error('brain-mcp-owned-binding-conflict');
    const removals = [];
    for (const entry of view.plugins) {
        if (!/brain-recall|symbiosis-brain-recall/i.test(entry.spec) || entry.spec === pluginModule || entry.options?.adapterId === ADAPTER_OWNER)
            continue;
        const legacy = migrationPlan.items.find(item => sameLogicalPath(item.path, modulePath(entry.spec, root) ?? resolve(root, entry.spec)));
        if (!legacy || legacy.action !== 'backup-and-remove')
            throw new Error('active-legacy-plugin-conflict');
        removals.push({ path: entry.path, value: undefined, identity: entry.spec });
    }
    const desired = await pluginEdits(config, { target: configPath, root, module: pluginModule, owner: SERVER_OWNER, prior: priorOperations, removals,
        options: { adapterId: ADAPTER_OWNER, enabled: true, python: input.pythonExe, tools: input.packageDir, vault: input.vault,
            shell: process.platform === 'win32' ? 'powershell' : 'bash', mcpServer: existing?.name ?? 'symbiosis-brain' } });
    if (existing) {
        if (ownedMcp.length) {
            const value = { ...existing.value, command: input.mcpCommand };
            brainLaunch({ ...existing, value }, input);
            desired.push({ path: existing.path, value, ownershipId: MCP_OWNER });
        }
        else {
            brainLaunch(existing, input);
            externalBindings.push(configBinding('mcp', configPath, existing.path, configText));
            diagnostics.push('existing-correct-brain-mcp-preserved');
        }
    }
    else {
        if (config.mcp === undefined)
            desired.push({ path: ['mcp'], value: {} });
        if (view.mcpPath.length === 2 && !Object.hasOwn(record(config.mcp) ?? {}, 'servers'))
            desired.push({ path: view.mcpPath, value: {} });
        desired.push({ path: [...view.mcpPath, 'symbiosis-brain'], ownershipId: MCP_OWNER,
            value: { type: 'local', command: input.mcpCommand, ...(view.mcpPath.length === 2 ? { disabled: false } : { enabled: true }) } });
    }
    const skills = await matchingSkill(view, root, input.skillsDir);
    const priorSkills = priorOperations.filter(op => op.kind === 'json' && op.ownershipId === SKILLS_OWNER);
    const ownedSkill = priorSkills[0];
    const oldSkill = ownedSkill && view.skills.find(entry => isDeepStrictEqual(entry.path.slice(0, -1), ownedSkill.path?.slice(0, -1))
        && entry.value === ownedSkill.afterValue);
    if (priorSkills.length > 1 || (ownedSkill && (ownedSkill.target !== configPath || !oldSkill || (skills && skills !== oldSkill))))
        throw new Error('skills-ownership-conflict');
    if (skills) {
        if (!ownedSkill)
            externalBindings.push(configBinding('skills', configPath, skills.path, configText));
    }
    else {
        if (config.skills === undefined && view.skillsPath.length === 2)
            desired.push({ path: ['skills'], value: {} });
        if (config.skills === undefined || (view.skillsPath.length === 2 && !Object.hasOwn(record(config.skills) ?? {}, 'paths')))
            desired.push({ path: view.skillsPath, value: [] });
        desired.push({ path: oldSkill?.path ?? [...view.skillsPath, view.skills.length], value: input.skillsDir,
            identity: oldSkill?.value ?? input.skillsDir, afterIdentity: input.skillsDir, ownershipId: SKILLS_OWNER });
    }
    addJsonChanges(configPath, configText, operations, desired, backupRoot);
    const projectRoot = resolve(input.projectRoot ?? process.cwd());
    for (const projectConfigDir of input.releaseRepair ? [] : [projectRoot, join(projectRoot, '.opencode')]) {
        for (const name of configNames) {
            const target = join(projectConfigDir, name);
            const projectText = await readOptional(target);
            if (projectText === null || target === configPath)
                continue;
            const projectPlugins = profileView(validateHostConfig(projectText)).plugins;
            const removals = [];
            for (const entry of projectPlugins) {
                if (!/brain-recall|symbiosis-brain-recall/i.test(entry.spec))
                    continue;
                const legacyPath = modulePath(entry.spec, projectConfigDir) ?? resolve(projectRoot, entry.spec);
                const legacy = migrationPlan.items.find(item => sameLogicalPath(item.path, legacyPath));
                if (!legacy || legacy.action !== 'backup-and-remove')
                    throw new Error('project-legacy-plugin-reference-conflict');
                removals.push({ path: entry.path, value: undefined, identity: entry.spec });
            }
            if (removals.length)
                addJsonChanges(target, projectText, operations, removals, backupRoot);
        }
    }
    const tuiDir = resolve(input.tuiConfigDir ?? root);
    const tuiPath = join(tuiDir, 'tui.json');
    const tuiBytes = await readRegular(tuiPath);
    let tuiText = tuiBytes === null ? null : text(tuiBytes);
    if (tuiText === null) {
        operations.push(opFile(tuiPath, null, '{}\n'));
        tuiText = '{}\n';
    }
    const tuiConfig = validateHostConfig(tuiText);
    const tuiEdits = await pluginEdits(tuiConfig, { target: tuiPath, root: tuiDir, module: pluginModule, owner: TUI_OWNER, prior: priorOperations,
        options: { adapterId: ADAPTER_OWNER, enabled: true } });
    addJsonChanges(tuiPath, tuiText, operations, tuiEdits, backupRoot);
    const commands = renderCommands();
    const existingCommands = await commandFiles(root, config);
    for (const name of commandNames) {
        const locations = ['command', 'commands'].map(dir => join(root, dir, `${name}.md`));
        const owned = locations.filter(target => ownedTargets.has(target));
        const actual = existingCommands.get(name);
        if (owned.length > 1 || (owned.length && actual?.target !== owned[0]))
            throw new Error('owned-command-conflict');
        if (owned.length) {
            const target = owned[0];
            const before = ownedTargets.get(target);
            if (before == null || !actual.bytes.equals(Buffer.from(before)))
                throw new Error('owned-command-conflict');
            if (before !== commands[name])
                operations.push(opFile(target, before, commands[name], join(backupRoot, `${randomUUID()}.bak`)));
        }
        else if (actual) {
            const raw = actual.bytes;
            if (!raw.equals(Buffer.from(commands[name])) && !raw.equals(Buffer.from(commands[name].replaceAll('\n', '\r\n'))))
                throw new Error('owned-command-conflict');
            externalBindings.push({ kind: 'command', path: [], target: actual.target, sha256: bindingHash(raw) });
        }
        else
            operations.push(opFile(locations[view.native ? 1 : 0], null, commands[name]));
    }
    const skillDiagnostics = await duplicateSkillDiagnostics(input.skillsDir);
    diagnostics.push(...skillDiagnostics);
    if (skillDiagnostics.some((item) => item.startsWith('skill-precedence-unknown:')))
        throw new Error(`canonical-skill-precedence-conflict:${skillDiagnostics.join(',')}`);
    diagnostics.push(...migrationPlan.diagnostics);
    for (const item of migrationPlan.items) {
        if (item.action === 'decision-required')
            throw new Error(`migration-decision-required:${item.path}`);
        if (item.action === 'keep')
            throw new Error(`active-legacy-plugin-kept-conflict:${item.path}`);
        if (item.action !== 'backup-and-remove')
            continue;
        const backup = join(backupRoot, `${item.fingerprint}-${item.path.split(/[\\/]/).pop()}`);
        operations.push(opFile(item.path, await readOptional(item.path), null, backup));
    }
    for (const op of operations) {
        if (op.kind === 'file' && op.before !== null && op.backup)
            diagnostics.push(`backup:${op.backup}`);
    }
    return { root, configPath, journalPath, pythonExe: input.pythonExe, resourceInput: structuredClone(input), runtimeIdentity: identity, externalBindings, artifacts, operations, priorOperations, baseReceiptTransactionId, transactionId: randomUUID(), diagnostics };
}
async function writeOperation(operation, pythonExe, release) {
    if (operation.kind === 'file') {
        await release.recover(operation.target, pythonExe);
        const currentFile = await readOptional(operation.target);
        if (currentFile !== operation.before)
            throw new Error(`install-conflict:${operation.target}`);
        if (operation.backup && operation.before !== null) {
            const existing = await readOptional(operation.backup);
            if (existing !== null && existing !== operation.before)
                throw new Error('backup-conflict');
            if (existing === null)
                await release.write(operation.backup, operation.before);
        }
        await release.conditional(operation.target, operation.after, hashText(currentFile), pythonExe);
        return;
    }
    if (operation.backup && operation.backupContent !== undefined) {
        const existing = await readOptional(operation.backup);
        if (existing !== null && existing !== operation.backupContent)
            throw new Error('backup-conflict');
        if (existing === null)
            await release.write(operation.backup, operation.backupContent);
    }
    await release.recover(operation.target, pythonExe);
    const current = await readOptional(operation.target);
    if (current === null)
        throw new Error(`missing-json-target:${operation.target}`);
    const change = operationChange(operation);
    if (!isJsonChangeAtBefore(current, change))
        throw new Error('install-json-preimage-conflict');
    const updated = applyJsonChange(current, change, 'forward');
    validateHostConfig(updated);
    await release.conditional(operation.target, updated, hashText(current), pythonExe);
}
async function preflightOperations(operations) {
    const projected = new Map();
    const targets = new Map();
    for (const operation of operations)
        targets.set(operation.target, [...(targets.get(operation.target) ?? []), operation]);
    for (const [target, group] of targets) {
        let current = await readOptional(target);
        for (const operation of group) {
            if (operation.kind === 'file') {
                if (current !== operation.before)
                    throw new Error('stale-install-plan:file-preimage');
                current = operation.after;
            }
            else {
                if (current === null)
                    throw new Error(`stale-install-plan:${target}`);
                try {
                    const change = operationChange(operation);
                    if (!isJsonChangeAtBefore(current, change))
                        throw new Error('install-json-preimage-conflict');
                    current = applyJsonChange(current, change, 'forward');
                    validateHostConfig(current);
                }
                catch {
                    throw new Error('stale-install-plan:json-preimage');
                }
            }
        }
        projected.set(target, current);
    }
    return projected;
}
export async function applyInstall(plan, options = {}) {
    if (!sameLogicalPath(plan.resourceInput.configDir, plan.root) || !sameLogicalPath(plan.resourceInput.pythonExe, plan.pythonExe)
        || JSON.stringify(portableMcpCommand(plan.resourceInput.pythonExe, plan.resourceInput.vault)) !== JSON.stringify(plan.resourceInput.mcpCommand))
        throw new Error('stale-install-plan-resource-binding');
    const revalidatedArtifacts = await validateRuntimeResources(plan.resourceInput);
    if (JSON.stringify(revalidatedArtifacts) !== JSON.stringify(plan.artifacts))
        throw new Error('stale-install-plan-resource-changed');
    await validateInstallState(plan.root);
    for (const target of new Set(plan.operations.map((operation) => operation.target)))
        await validatePhysicalPath(target);
    const release = await acquireInstallLock(plan.root, plan.pythonExe, plan.resourceInput.packageDir);
    try {
        const checkIdentity = async () => {
            release.assertHeld();
            if (!isDeepStrictEqual(await runtimeIdentity(plan.pythonExe, plan.resourceInput.vault), plan.runtimeIdentity))
                throw new Error('runtime-path-changed-conflict');
        };
        await checkIdentity();
        const snapshot = await readProfile(plan.root);
        if (snapshot.path !== plan.configPath)
            throw new Error('profile-target-changed-conflict');
        for (const binding of plan.externalBindings) {
            if (!validExternalBinding(binding, plan.root))
                throw new Error('ownership-external-bindings-invalid');
            const current = binding.kind === 'command' ? await readRegular(binding.target) : null;
            if ((binding.kind === 'command' ? current && bindingHash(current)
                : binding.target === snapshot.path && snapshot.text !== null && configBinding(binding.kind, binding.target, binding.path, snapshot.text).sha256) !== binding.sha256)
                throw new Error('external-binding-changed-conflict');
        }
        if (await readOptional(plan.journalPath)) {
            const recovery = await recoverJournalUnlocked(plan.journalPath, { lease: release });
            if (recovery.status === 'conflict')
                throw new Error(`unfinished-install-conflict:${recovery.conflicts.join(',')}`);
        }
        const receiptPath = join(dirname(plan.journalPath), 'receipt.json');
        const receiptText = await readOptional(receiptPath);
        const previousReceipt = receiptText ? validateReceipt(JSON.parse(receiptText)) : undefined;
        if ((previousReceipt?.transactionId ?? null) !== plan.baseReceiptTransactionId)
            throw new Error('stale-install-plan-receipt-changed');
        if (previousReceipt) {
            await validateReceiptFilesystem(previousReceipt);
            await verifyReceiptIntegration(previousReceipt);
            await recoverConditionalTargets(previousReceipt.operations, plan.pythonExe, release);
            await verifyOwnedState(previousReceipt.operations);
        }
        await recoverConditionalTargets(plan.operations, plan.pythonExe, release);
        const projected = await preflightOperations(plan.operations);
        const profile = await readProfile(plan.root);
        const plannedText = projected.get(plan.configPath) ?? profile.text;
        if (profile.path !== plan.configPath || plannedText === null)
            throw new Error('profile-target-changed-conflict');
        const owned = mergeOwnership(previousReceipt?.operations ?? [], plan.operations);
        await verifyIntegration(plan.root, plan.configPath, plannedText, owned, plan.externalBindings, plan.resourceInput, plan.operations);
        const serverBytes = await readFile(plan.artifacts.serverPath);
        const tuiBytes = await readFile(plan.artifacts.tuiPath);
        if (createHash('sha256').update(serverBytes).digest('hex') !== plan.artifacts.serverSha256
            || createHash('sha256').update(tuiBytes).digest('hex') !== plan.artifacts.tuiSha256)
            throw new Error('stale-install-plan-artifact-changed');
        const state = dirname(plan.journalPath);
        await release.mkdir(state);
        const journal = { schema: 1, transactionId: plan.transactionId, phase: 'prepared', root: plan.root, pythonExe: plan.pythonExe, packageDir: plan.resourceInput.packageDir, artifacts: plan.artifacts, operations: structuredClone(plan.operations), targetManifest: [...new Set(plan.operations.map((operation) => resolve(operation.target)))], reversedTargets: [], updatedAt: new Date().toISOString() };
        await saveLockedJournal(plan.journalPath, journal, release);
        journal.phase = 'applying';
        await saveLockedJournal(plan.journalPath, journal, release);
        let writes = 0;
        for (const op of journal.operations) {
            op.progress = 'writing';
            await saveLockedJournal(plan.journalPath, journal, release);
            if (options.crashDuringWrite === writes + 1)
                process.kill(process.pid, 'SIGKILL');
            await release.mkdir(dirname(op.target));
            if (op.backup)
                await release.mkdir(dirname(op.backup));
            await writeOperation(op, plan.pythonExe, release);
            op.progress = 'done';
            writes++;
            await saveLockedJournal(plan.journalPath, journal, release);
            if (options.crashAfterWrite === writes)
                process.kill(process.pid, 'SIGKILL');
            if (options.failAfter === writes)
                throw new Error('injected-install-failure');
        }
        await checkIdentity();
        const installed = await readProfile(plan.root);
        if (installed.path !== plan.configPath || installed.text === null)
            throw new Error('profile-target-changed-conflict');
        const installedOwnership = mergeOwnership(previousReceipt?.operations ?? [], journal.operations);
        await verifyIntegration(plan.root, installed.path, installed.text, installedOwnership, plan.externalBindings, plan.resourceInput);
        const receipt = { schema: 1, transactionId: journal.transactionId, root: plan.root, pythonExe: plan.pythonExe, packageDir: plan.resourceInput.packageDir, artifacts: plan.artifacts,
            journal: plan.journalPath, operations: installedOwnership, runtimeIdentity: plan.runtimeIdentity, externalBindings: plan.externalBindings,
            targetManifest: [...new Set(installedOwnership.map((operation) => resolve(operation.target)))],
            installedAt: new Date().toISOString() };
        await release.write(join(state, 'receipt.json'), `${JSON.stringify(receipt, null, 2)}\n`);
        if (options.crashAfterReceipt)
            process.kill(process.pid, 'SIGKILL');
        journal.phase = 'committed';
        await saveLockedJournal(plan.journalPath, journal, release);
        await release.remove(plan.journalPath);
        return receipt;
    }
    finally {
        await release();
    }
}
export async function reverseTarget(operations, observed) {
    const target = operations[0].target;
    let current = observed;
    const baseline = operations[0].baseContent ?? (operations[0].kind === 'file' ? operations[0].before : undefined);
    if (baseline !== undefined && current === baseline)
        return { status: 'ok', target, content: current };
    const observedHash = hashText(current);
    const matchesOwnedHash = current !== null && operations.some(op => op.kind === 'json' && op.after === observedHash);
    if (baseline !== undefined && matchesOwnedHash) {
        // A repair's after-hash can include foreign edits. Restore the whole file only if owned edits alone reproduce it.
        let replay = baseline;
        try {
            for (const op of operations) {
                if (op.kind === 'file' && replay === op.before)
                    replay = op.after;
                else if (op.kind === 'json' && replay !== null)
                    replay = applyJsonChange(replay, operationChange(op), 'forward');
                else
                    throw new Error('ownership-replay-mismatch');
            }
            if (replay === current)
                return { status: 'ok', target, content: baseline };
        }
        catch { /* Use the per-edit checks below. */ }
    }
    const createdFile = operations.find((operation) => operation.kind === 'file' && operation.before === null);
    const finalOwnedHash = [...operations].reverse().find(op => op.after !== null)?.after;
    if (createdFile && current !== null && observedHash !== finalOwnedHash && containsJsoncComment(current))
        return { status: 'conflict', target, content: current, reason: 'user-comment-in-created-config' };
    const alreadyBefore = operations.every((operation) => operation.kind === 'file'
        ? current === operation.before
        : (current === null && operation.beforeValue === undefined) || (current !== null && isJsonChangeAtBefore(current, operationChange(operation))));
    if (alreadyBefore) {
        const fileOperation = operations.find((operation) => operation.kind === 'file');
        return { status: 'ok', target, content: fileOperation ? fileOperation.before : current };
    }
    for (const operation of [...operations].reverse()) {
        if (operation.kind === 'file') {
            if (current === operation.before)
                continue;
            if (current !== operation.after && !(operation.before === null && isOwnedEmptyJson(current)))
                if (operation.before === null && current !== null) {
                    try {
                        validateHostConfig(current);
                    }
                    catch {
                        return { status: 'conflict', target, content: current, reason: 'file-value-mismatch' };
                    }
                }
                else
                    return { status: 'conflict', target, content: current, reason: 'file-value-mismatch' };
            if (operation.before === null && current !== null && !isOwnedEmptyJson(current))
                return { status: 'ok', target, content: current };
            current = operation.before;
        }
        else {
            if (current === null)
                return { status: 'conflict', target, content: null, reason: 'json-target-missing' };
            try {
                if (operation.afterContent && hasJsonChangeCommentDrift(operation.afterContent, current, operationChange(operation)))
                    return { status: 'conflict', target, content: current, reason: 'comment-changed-on-owned-json-node' };
                current = applyJsonChange(current, { ...operationChange(operation), afterContent: operation.afterContent, baseContent: operation.baseContent }, 'reverse');
                validateHostConfig(current);
            }
            catch (error) {
                return { status: 'conflict', target, content: current, reason: error instanceof Error ? error.message : 'json-value-mismatch' };
            }
        }
    }
    return { status: 'ok', target, content: current };
}
async function recoverJournalUnlocked(journalPath, options) {
    const text = await readOptional(journalPath);
    if (text === null)
        return { status: 'clean', conflicts: [] };
    const journal = validateJournal(JSON.parse(text));
    validateJournalLocation(journalPath, journal);
    await validatePhysicalPath(journal.packageDir);
    for (const target of journal.targetManifest)
        await validatePhysicalPath(target);
    for (const operation of journal.operations)
        if (operation.backup)
            await validatePhysicalPath(operation.backup);
    const receiptText = await readOptional(join(dirname(journalPath), 'receipt.json'));
    if (receiptText) {
        try {
            const receipt = validateReceipt(JSON.parse(receiptText));
            if (receipt.schema === 1 && receipt.transactionId === journal.transactionId) {
                await options.lease.remove(journalPath);
                return { status: 'recovered', conflicts: [] };
            }
        }
        catch { /* An invalid receipt does not certify transaction commit. */ }
    }
    if (journal.phase === 'committed') {
        await options.lease.remove(journalPath);
        return { status: 'recovered', conflicts: [] };
    }
    const groups = new Map();
    for (const operation of journal.operations)
        if (operation.progress !== 'pending' && operation.progress !== 'reversed') {
            groups.set(operation.target, [...(groups.get(operation.target) ?? []), operation]);
        }
    const conflicts = [];
    let reverseWrites = 0;
    for (const group of [...groups.values()].reverse()) {
        const target = group[0].target;
        if (journal.reversedTargets.includes(target))
            continue;
        await options.lease.recover(target, journal.pythonExe);
        const observed = await readOptional(target);
        const plan = await reverseTarget(group, observed);
        if (plan.status === 'conflict') {
            conflicts.push(`${target}:${plan.reason ?? 'ownership-conflict'}`);
            continue;
        }
        for (const operation of group)
            operation.progress = 'reversing';
        await saveLockedJournal(journalPath, journal, options.lease);
        if (options.crashDuringReverseWrite === reverseWrites + 1)
            process.kill(process.pid, 'SIGKILL');
        // Absent-to-absent recovery under a missing parent has no filesystem mutation;
        // a later user-created path is not owned by this transaction.
        const missingParent = await stat(dirname(target)).then(() => false).catch((error) => {
            if (error.code === 'ENOENT')
                return true;
            throw error;
        });
        if (observed !== null || plan.content !== null || !missingParent) {
            try {
                await options.lease.conditional(target, plan.content, hashText(observed), journal.pythonExe);
            }
            catch (error) {
                conflicts.push(`${target}:${error instanceof Error ? error.message : 'conditional-commit-failed'}`);
                continue;
            }
        }
        reverseWrites++;
        if (options.crashAfterReverseWrite === reverseWrites)
            process.kill(process.pid, 'SIGKILL');
        for (const operation of group)
            operation.progress = 'reversed';
        journal.reversedTargets.push(target);
        await saveLockedJournal(journalPath, journal, options.lease);
    }
    journal.phase = conflicts.length ? 'conflict' : 'committed';
    await saveLockedJournal(journalPath, journal, options.lease);
    if (!conflicts.length)
        await options.lease.remove(journalPath);
    return { status: conflicts.length ? 'conflict' : 'recovered', conflicts };
}
export async function recoverInstall(journalPath, options = {}) {
    await validatePhysicalPath(journalPath);
    const text = await readOptional(journalPath);
    if (text === null)
        return { status: 'clean', conflicts: [] };
    const journal = validateJournal(JSON.parse(text));
    validateJournalLocation(journalPath, journal);
    await validateInstallState(journal.root);
    await validatePhysicalPath(journal.packageDir);
    const release = await acquireInstallLock(journal.root, journal.pythonExe, journal.packageDir);
    try {
        return await recoverJournalUnlocked(journalPath, { ...options, lease: release });
    }
    finally {
        await release();
    }
}
export async function inspectInstall(root) {
    await validateInstallState(resolve(root));
    const journal = join(resolve(root), ownDir, 'journal.json');
    const pending = await readOptional(journal);
    if (pending) {
        const pendingJournal = validateJournal(JSON.parse(pending));
        if (!sameLogicalPath(pendingJournal.root, resolve(root)))
            return { status: 'conflict', conflicts: ['journal-root-mismatch'], diagnostics: ['journal-root-mismatch'], journal };
        let recovery;
        try {
            recovery = await recoverInstall(journal);
        }
        catch (error) {
            if (error instanceof Error && error.message === 'installation-locked')
                return { status: 'incomplete', conflicts: [], diagnostics: ['installation-currently-active', `project-local-scan:${resolve(root)}`], journal };
            throw error;
        }
        if (recovery.status === 'conflict')
            return { status: 'conflict', conflicts: recovery.conflicts, diagnostics: ['unfinished-transaction-conflict', `project-local-scan:${resolve(root)}`], journal };
    }
    const receiptText = await readOptional(join(resolve(root), ownDir, 'receipt.json'));
    if (!receiptText) {
        const migration = await planMigration({ roots: defaultLegacyRoots(resolve(root)), backupDir: join(resolve(root), ownDir, 'backups'), decisions: {} });
        const projectLegacy = await inspectProjectLegacy(process.cwd(), resolve(root));
        const legacyConflicts = [...migration.items.map((item) => item.path), ...projectLegacy.paths];
        return { status: legacyConflicts.length ? 'conflict' : 'absent', conflicts: [...new Set(legacyConflicts)], diagnostics: [...migration.diagnostics, ...projectLegacy.diagnostics] };
    }
    const receipt = validateReceipt(JSON.parse(receiptText));
    const conflicts = [];
    if (!sameLogicalPath(receipt.root, resolve(root)) || !sameLogicalPath(receipt.journal, resolve(root, ownDir, 'journal.json')))
        return { status: 'conflict', conflicts: ['receipt-root-mismatch'], diagnostics: ['receipt-root-mismatch'] };
    await validateReceiptFilesystem(receipt);
    if (receipt.runtimeIdentity) {
        try {
            // Inspection must not launch an interpreter read from a receipt. Apply checks again under its lock.
            await verifyReceiptIntegration(receipt);
            if (await readOptional(journal) || await readOptional(join(receipt.root, ownDir, 'receipt.json')) !== receiptText)
                throw new Error('inspection-snapshot-changed');
        }
        catch {
            conflicts.push('external-or-runtime-binding-conflict');
        }
    }
    for (const [path, expectedHash] of [[receipt.artifacts.serverPath, receipt.artifacts.serverSha256], [receipt.artifacts.tuiPath, receipt.artifacts.tuiSha256]]) {
        const bytes = await readFile(path).catch(() => undefined);
        if (!bytes || createHash('sha256').update(bytes).digest('hex') !== expectedHash)
            conflicts.push(path);
    }
    const byTarget = new Map();
    for (const op of receipt.operations)
        byTarget.set(op.target, [...(byTarget.get(op.target) ?? []), op]);
    for (const group of byTarget.values()) {
        if ((await reverseTarget(group, await readOptional(group[0].target))).status === 'conflict')
            conflicts.push(group[0].target);
    }
    const migration = await planMigration({ roots: defaultLegacyRoots(resolve(root)), backupDir: join(resolve(root), ownDir, 'backups'), decisions: {} });
    const legacyConflicts = migration.items.map((item) => item.path);
    const projectLegacy = await inspectProjectLegacy(process.cwd(), resolve(root));
    legacyConflicts.push(...projectLegacy.paths);
    const installedSkillsPath = receipt.operations.find(operation => operation.kind === 'json' && operation.ownershipId === SKILLS_OWNER)?.afterValue;
    const managedSkills = join(receipt.packageDir, 'skills');
    const externalSkills = receipt.externalBindings?.some(binding => binding.kind === 'skills')
        ? (await stat(managedSkills).catch(() => undefined))?.isDirectory() ? managedSkills : resolve(receipt.packageDir, '..', '..', 'skills') : undefined;
    const skillsPath = externalSkills ?? installedSkillsPath;
    const skillDiagnostics = typeof skillsPath === 'string' ? await duplicateSkillDiagnostics(skillsPath) : ['canonical-skills-path-not-owned'];
    return { status: conflicts.length || legacyConflicts.length || skillDiagnostics.length > 0 ? 'conflict' : 'installed', conflicts: [...new Set([...conflicts, ...legacyConflicts, ...skillDiagnostics])], diagnostics: [...migration.diagnostics, ...projectLegacy.diagnostics, ...skillDiagnostics] };
}
export async function removeOwned(receipt, expectedRoot) {
    receipt = validateReceipt(receipt);
    if (!sameLogicalPath(receipt.root, resolve(expectedRoot)))
        return { status: 'conflict', conflicts: ['receipt-root-mismatch'] };
    await validateInstallState(resolve(expectedRoot));
    const release = await acquireInstallLock(expectedRoot, receipt.pythonExe, receipt.packageDir);
    try {
        const currentReceiptText = await readOptional(join(receipt.root, ownDir, 'receipt.json'));
        if (currentReceiptText === null)
            return { status: 'conflict', conflicts: ['current-receipt-missing'] };
        let currentReceipt;
        try {
            currentReceipt = validateReceipt(JSON.parse(currentReceiptText));
        }
        catch {
            return { status: 'conflict', conflicts: ['current-receipt-invalid'] };
        }
        if (currentReceipt.transactionId !== receipt.transactionId)
            return { status: 'conflict', conflicts: ['stale-remove-receipt'] };
        const recovery = await recoverJournalUnlocked(receipt.journal, { lease: release });
        if (recovery.status === 'conflict')
            return { status: 'conflict', conflicts: recovery.conflicts };
        if (!sameLogicalPath(receipt.journal, resolve(receipt.root, ownDir, 'journal.json'))
            || resolve(receipt.root) !== receipt.root)
            return { status: 'conflict', conflicts: ['receipt-location-invalid'] };
        await validateReceiptFilesystem(receipt);
        const journal = { schema: 1, transactionId: randomUUID(), phase: 'applying', root: receipt.root,
            pythonExe: receipt.pythonExe, packageDir: receipt.packageDir, artifacts: receipt.artifacts, operations: structuredClone(receipt.operations.map((operation) => ({ ...operation, progress: 'done' }))),
            targetManifest: receipt.targetManifest, reversedTargets: [], updatedAt: new Date().toISOString() };
        await saveLockedJournal(receipt.journal, journal, release);
        const removal = await recoverJournalUnlocked(receipt.journal, { lease: release });
        const conflicts = removal.conflicts;
        if (!conflicts.length)
            await release.remove(join(receipt.root, ownDir, 'receipt.json'));
        return { status: conflicts.length ? 'conflict' : 'removed', conflicts };
    }
    finally {
        await release();
    }
}

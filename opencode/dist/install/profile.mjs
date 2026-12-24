import { createHash } from 'node:crypto';
import { isAbsolute, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { findNodeAtLocation, parseTree, printParseErrorCode } from 'jsonc-parser';
export const ADAPTER_OWNER = 'symbiosis-brain-opencode-v1';
export const PORTABLE_SERVER = 'from symbiosis_brain.install_cli import main; main()';
function tree(text) {
    const errors = [];
    const root = parseTree(text, errors, { allowTrailingComma: true, disallowComments: false });
    if (!root || errors.length)
        throw new Error(`invalid-config:${errors.map(e => printParseErrorCode(e.error)).join(',')}`);
    return root;
}
function nodeValue(node, source) {
    if (node.type === 'array')
        return (node.children ?? []).map(item => nodeValue(item, source));
    if (node.type === 'object') {
        const keys = new Set();
        return Object.fromEntries((node.children ?? []).map(property => {
            const [key, value] = property.children;
            if (typeof key?.value !== 'string' || keys.has(key.value))
                throw new Error('invalid-config:duplicate-key');
            keys.add(key.value);
            return [key.value, nodeValue(value, source)];
        }));
    }
    if (source !== undefined && node.type === 'number' && !/^(?:0|-?[1-9][0-9]*)$/.test(source.slice(node.offset, node.offset + node.length)))
        throw new Error('external-json-number-unsupported');
    return node.type === 'null' ? null : node.value;
}
export function parseConfig(text) {
    const root = tree(text);
    if (root.type !== 'object')
        throw new Error('invalid-config:expected-object');
    return nodeValue(root);
}
export function canonicalJson(value) {
    const stack = new Set();
    const invalid = () => new Error('external-json-value-unsupported');
    const string = (part) => {
        if (/[\uD800-\uDFFF]/u.test(part))
            throw invalid();
        return JSON.stringify(part);
    };
    function encode(item) {
        if (item === null || typeof item === 'boolean')
            return JSON.stringify(item);
        if (typeof item === 'string')
            return string(item);
        if (typeof item === 'number' && Number.isSafeInteger(item) && !Object.is(item, -0))
            return String(item);
        if (typeof item !== 'object' || stack.has(item))
            throw invalid();
        stack.add(item);
        try {
            const descriptors = Object.getOwnPropertyDescriptors(item);
            const value = (key) => {
                const desc = Object.hasOwn(descriptors, key) ? descriptors[key] : undefined;
                if (!desc?.enumerable || !Object.hasOwn(desc, 'value'))
                    throw invalid();
                return encode(desc.value);
            };
            if (Array.isArray(item)) {
                if (Object.getPrototypeOf(item) !== Array.prototype || Reflect.ownKeys(descriptors).length !== item.length + 1)
                    throw invalid();
                return `[${Array.from({ length: item.length }, (_, index) => value(String(index))).join(',')}]`;
            }
            if (![Object.prototype, null].includes(Object.getPrototypeOf(item)))
                throw invalid();
            const keys = Reflect.ownKeys(descriptors).map(key => {
                if (typeof key !== 'string')
                    throw invalid();
                return { key, escaped: string(key), utf8: Buffer.from(key) };
            });
            keys.sort((a, b) => Buffer.compare(a.utf8, b.utf8));
            return `{${keys.map(({ key, escaped }) => `${escaped}:${value(key)}`).join(',')}}`;
        }
        finally {
            stack.delete(item);
        }
    }
    return encode(value);
}
export function bindingHash(bytes) {
    return createHash('sha256').update(bytes).digest('hex');
}
export function configBindingHash(text, path) {
    const root = tree(text);
    nodeValue(root); // Reject duplicate keys anywhere, before looking up an identity.
    const node = findNodeAtLocation(root, path);
    if (!node)
        throw new Error('external-binding-path-missing');
    return bindingHash(canonicalJson(nodeValue(node, text)));
}
export function record(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value))
        return undefined;
    const proto = Object.getPrototypeOf(value);
    return proto === Object.prototype || proto === null ? value : undefined;
}
export function pluginEntry(value, path) {
    if (typeof value === 'string' && value)
        return { spec: value, path, value };
    const native = path[0] === 'plugins' ? record(value) : undefined;
    const spec = path[0] === 'plugins' ? native?.package : Array.isArray(value) && value.length === 2 ? value[0] : undefined;
    const options = native ? native.options : Array.isArray(value) ? value[1] : undefined;
    const settings = record(options);
    if (typeof spec !== 'string' || !spec || (!settings && (!native || Object.hasOwn(native, 'options'))))
        throw new Error('schema-invalid:plugin');
    return { spec, path, value, options: settings };
}
export function profileView(config) {
    const servers = [];
    const mcp = config.mcp === undefined ? {} : record(config.mcp);
    if (!mcp)
        throw new Error('schema-invalid:mcp');
    let nestedMcp = false;
    const names = new Set();
    const addServer = (name, value, parent) => {
        const entry = record(value);
        if (!entry || (entry.command !== undefined && (!Array.isArray(entry.command) || entry.command.some(part => typeof part !== 'string'))))
            throw new Error('schema-invalid:mcp');
        if (names.has(name))
            throw new Error('mcp-dual-declaration-conflict');
        names.add(name);
        servers.push({ name, path: [...parent, name], value: entry });
    };
    for (const [name, value] of Object.entries(mcp)) {
        if (name === 'servers' || name === 'timeout') {
            const reserved = record(value);
            if (reserved?.type === 'local' || reserved?.type === 'remote') {
                if (Object.entries(reserved).some(([key, item]) => !['environment', 'timeout', 'oauth', 'headers'].includes(key) && record(item)))
                    throw new Error('mcp-reserved-name-conflict');
            }
            else {
                if (name === 'timeout' && typeof value === 'number')
                    continue;
                if (!reserved || Object.keys(reserved).some(key => ['type', 'command', 'enabled', 'disabled', 'url'].includes(key) && !record(reserved[key])))
                    throw new Error('mcp-reserved-name-conflict');
                nestedMcp = true;
                if (name === 'servers')
                    for (const [key, item] of Object.entries(reserved))
                        addServer(key, item, ['mcp', 'servers']);
                else if (Object.values(reserved).some(item => typeof item !== 'number'))
                    throw new Error('mcp-reserved-name-conflict');
                continue;
            }
        }
        addServer(name, value, ['mcp']);
    }
    const native = nestedMcp || Array.isArray(config.skills) || config.plugins !== undefined;
    const skillsPath = Array.isArray(config.skills) || (config.skills === undefined && native) ? ['skills'] : ['skills', 'paths'];
    const skillValues = Array.isArray(config.skills) ? config.skills : record(config.skills)?.paths;
    if ((config.skills !== undefined && !Array.isArray(config.skills) && !record(config.skills))
        || (skillValues !== undefined && (!Array.isArray(skillValues) || skillValues.some(value => typeof value !== 'string' || !value))))
        throw new Error('schema-invalid:skills');
    const skills = (skillValues ?? []).map((value, index) => ({ value, path: [...skillsPath, index] }));
    const plugins = ['plugin', 'plugins'].flatMap(key => {
        const collection = config[key];
        if (collection === undefined)
            return [];
        if (!Array.isArray(collection))
            throw new Error('schema-invalid:plugin');
        return collection.map((item, index) => pluginEntry(item, [key, index]));
    });
    const nativeMcp = nestedMcp || (native && !servers.length && !Object.hasOwn(mcp, 'servers'));
    return { servers, skills, plugins, native, skillsPath, mcpPath: nativeMcp ? ['mcp', 'servers'] : ['mcp'],
        pluginKey: config.plugins !== undefined || (config.plugin === undefined && native) ? 'plugins' : 'plugin' };
}
export function brainServer(view, requested) {
    const names = ['brain', 'symbiosis-brain'];
    const matches = view.servers.filter(({ name, value }) => name === requested || names.includes(name.toLowerCase().replaceAll('_', '-'))
        || (Array.isArray(value.command) && value.command.some((part, index) => typeof part === 'string'
            && (/symbiosis_brain\.(?:server|install_cli)\b/i.test(part) || (index === 0 && /(?:^|[\\/])symbiosis[-_]brain(?:\.exe)?$/i.test(part))))));
    if (matches.length > 1 || (matches[0] && (requested ? matches[0].name !== requested : !names.includes(matches[0].name))))
        throw new Error('brain-mcp-declaration-conflict');
    return matches[0];
}
export function literalPath(value) {
    if (typeof value !== 'string' || !isAbsolute(value) || /[\u0000-\u001f]|\$\{|\{(?:env|file):|[\uD800-\uDFFF]/u.test(value))
        return false;
    if (process.platform !== 'win32')
        return !value.split('/').some(part => part === '.' || part === '..');
    // Drive-relative, UNC/device paths and Win32 aliases are not proof of a local launch path.
    return /^[A-Za-z]:[\\/]/.test(value) && !value.slice(3).split(/[\\/]/).some(part => /[. ]$|[<>:"|?*]/.test(part));
}
export function sameLogicalPath(value, expected) {
    return literalPath(value) && literalPath(expected) && resolve(value) === resolve(expected);
}
export function brainLaunch(server, expected, legacyModule = false) {
    const { value } = server;
    const fail = () => { throw new Error('brain-mcp-existing-binding-conflict'); };
    if (value.type !== 'local' || (Object.hasOwn(value, 'enabled') && value.enabled !== true)
        || (Object.hasOwn(value, 'disabled') && value.disabled !== false)
        || Object.keys(value).some(key => /^(?:cwd|working[_-]?directory|args|env|executable|shell)$/i.test(key)))
        return fail();
    const argv = value.command;
    if (!Array.isArray(argv))
        return fail();
    const [pythonExe, firstFlag] = argv;
    const isolated = firstFlag === '-I';
    const [flag, module, ...args] = argv.slice(isolated ? 2 : 1);
    const positions = flag === '-c' && module === PORTABLE_SERVER && args.length === 3 && args[0] === 'serve'
        ? args.slice(1) : !isolated && legacyModule && flag === '-m' && module === 'symbiosis_brain.server' ? args : [];
    const [vaultFlag, vault] = positions;
    if (positions.length !== 2 || vaultFlag !== '--vault' || !literalPath(pythonExe) || !literalPath(vault)
        || (expected.pythonExe !== undefined && !sameLogicalPath(pythonExe, expected.pythonExe))
        || (expected.vault !== undefined && !sameLogicalPath(vault, expected.vault)))
        return fail();
    const environment = value.environment === undefined ? {} : record(value.environment);
    if (!environment)
        return fail();
    const folded = new Set();
    for (const [key, item] of Object.entries(environment)) {
        const name = key.toUpperCase();
        if (!key || /[=\0]/.test(key) || typeof item !== 'string' || item.includes('\0') || folded.has(name)
            || /^(?:PYTHON|LD_|DYLD_)/.test(name) || /^(?:PATH|PATHEXT|SYSTEMROOT|WINDIR|COMSPEC|VIRTUAL_ENV|BASH_ENV|ENV|__PYVENV_LAUNCHER__)$/.test(name))
            return fail();
        folded.add(name);
        const runtimeKey = /^SYMBIOSIS_BRAIN_(?:OPENCODE_)?(PYTHON|VAULT|TOOLS)$/.exec(name)?.[1];
        if (runtimeKey) {
            const path = runtimeKey === 'VAULT' ? vault : runtimeKey === 'PYTHON' ? pythonExe : expected.packageDir;
            if (key !== name || !path || !sameLogicalPath(item, path))
                return fail();
        }
    }
    return { pythonExe, vault };
}
export function modulePath(spec, root) {
    if (spec.startsWith('file:')) {
        try {
            return fileURLToPath(spec);
        }
        catch {
            return undefined;
        }
    }
    return isAbsolute(spec) || /^\.{1,2}[\\/]/.test(spec) ? resolve(root, spec) : undefined;
}

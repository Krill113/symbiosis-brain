import { lstatSync, readFileSync, realpathSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, isAbsolute, join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { isDeepStrictEqual } from 'node:util'
import { validateHostConfig } from '../install/config-edit.ts'
import { ADAPTER_OWNER, brainLaunch, brainServer, configBindingHash, literalPath, modulePath, parseConfig, pluginEntry, profileView, record, sameLogicalPath, type ProfilePath } from '../install/profile.ts'

const SERVER = fileURLToPath(new URL('../server.ts', import.meta.url))
const physicalPath = realpathSync.native ?? realpathSync

function readProfileFile(path: string): string {
  const info = lstatSync(path)
  if (!info.isFile() || info.nlink !== 1 || info.size > 4 * 1024 * 1024 || !sameLogicalPath(physicalPath(path), path)) throw new Error('unverified profile file')
  return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(readFileSync(path))
}

// Read ownership only from the selected user profile, not the host's merged options.
export function installedRecallVault(runtime: { pythonExe: string; packageDir: string; vault: string; cwd?: string }): string | undefined {
  try {
    const env = process.env
    const configured = env.OPENCODE_CONFIG
    const root = configured ? dirname(configured) : env.OPENCODE_CONFIG_DIR
      || (env.XDG_CONFIG_HOME ? join(env.XDG_CONFIG_HOME, 'opencode') : join(homedir(), '.config', 'opencode'))
    if (!literalPath(root) || !literalPath(runtime.vault)) return undefined
    if (runtime.cwd && isAbsolute(runtime.cwd)) {
      const fromWorkspace = relative(physicalPath(runtime.cwd), physicalPath(root))
      if (!fromWorkspace || (!isAbsolute(fromWorkspace) && fromWorkspace !== '..' && !fromWorkspace.startsWith(`..${sep}`))) return undefined
    }
    const state = join(root, '.symbiosis-brain-install')
    const journal = join(state, 'journal.json')
    if (lstatSync(journal, { throwIfNoEntry: false })) return undefined
    const receipt = parseConfig(readProfileFile(join(state, 'receipt.json')))
    if (receipt.schema !== 1 || !sameLogicalPath(receipt.root, root) || !sameLogicalPath(receipt.journal, journal)
      || !sameLogicalPath(receipt.pythonExe, runtime.pythonExe) || !sameLogicalPath(receipt.packageDir, runtime.packageDir)
      || !sameLogicalPath(record(receipt.artifacts)?.serverPath, SERVER) || !Array.isArray(receipt.operations)) return undefined
    const profiles = ['opencode.jsonc', 'opencode.json'].map(name => join(root, name)).filter(path => lstatSync(path, { throwIfNoEntry: false }))
    if (profiles.length !== 1 || (configured && !sameLogicalPath(configured, profiles[0]!))) return undefined
    const target = profiles[0]!
    const proofs = receipt.operations.map(record).filter(op => op?.kind === 'json' && sameLogicalPath(op.target, target)
      && Array.isArray(op.path) && ['plugin', 'plugins'].includes(op.path[0])
      && ((op.path.length === 2 && Number.isSafeInteger(op.path[1]) && op.path[1] >= 0 && op.ownershipId === `${ADAPTER_OWNER}:server`)
        || (op.path[0] === 'plugin' && op.path.length === 1 && !Object.hasOwn(op, 'beforeValue'))))
    // Historical receipts can retain the original plugin array alongside its current entry.
    const indexed = proofs.filter(op => (op!.path as ProfilePath).length === 2)
    const current = indexed.length ? indexed : proofs
    if (current.length !== 1) return undefined
    const op = current[0]!
    const path = op.path as ProfilePath
    const after = path.length === 2 ? op.afterValue
      : Array.isArray(op.afterValue) && op.afterValue.length === 1 ? op.afterValue[0] : undefined
    const expected = pluginEntry(after, path)
    const module = dirname(SERVER)
    if (expected.spec !== module) return undefined
    const options = expected.options
    if (options?.adapterId !== ADAPTER_OWNER || options.enabled !== true || !sameLogicalPath(options.python, runtime.pythonExe)
      || !sameLogicalPath(options.tools, runtime.packageDir) || !literalPath(options.vault)) return undefined
    const source = readProfileFile(target)
    const view = profileView(validateHostConfig(source))
    const installed = view.plugins.filter(entry => {
      if (entry.options?.adapterId === ADAPTER_OWNER) return true
      const path = modulePath(entry.spec, root)
      if (!path) return false
      const matches = (value: string) => [module, SERVER].some(target => target.toLowerCase() === value.toLowerCase())
      if (matches(path)) return true
      try { return matches(physicalPath(path)) } catch { return false }
    })
    if (installed.length !== 1 || installed[0]!.path[0] !== path[0] || !isDeepStrictEqual(installed[0]!.value, expected.value)) return undefined
    const vault = physicalPath(runtime.vault)
    if (!sameLogicalPath(physicalPath(options.vault), vault)) return undefined
    if (receipt.runtimeIdentity !== undefined) {
      const identity = record(receipt.runtimeIdentity)
      if (!sameLogicalPath(identity?.vault, runtime.vault) || !sameLogicalPath(identity?.vaultRealpath, vault)
        || !sameLogicalPath(identity?.pythonRealpath, physicalPath(runtime.pythonExe))) return undefined
    }
    if (receipt.externalBindings !== undefined) {
      if (!Array.isArray(receipt.externalBindings)) return undefined
      const mcp = brainServer(view)
      if (!mcp || options.mcpServer !== mcp.name) return undefined
      brainLaunch(mcp, runtime)
      const external = receipt.externalBindings.map(record).filter(binding => binding?.kind === 'mcp')
      if (external.length > 1 || (external.length === 1 && (!sameLogicalPath(external[0]!.target, target)
        || !isDeepStrictEqual(external[0]!.path, mcp.path) || external[0]!.sha256 !== configBindingHash(source, mcp.path)))) return undefined
    }
    return vault
  } catch {
    return undefined
  }
}

import { lstatSync, readFileSync, realpathSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, isAbsolute, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { isDeepStrictEqual } from 'node:util'
import { validateHostConfig } from '../install/config-edit.ts'

const OWNER = 'symbiosis-brain-opencode-v1'
const SERVER = fileURLToPath(new URL('../server.ts', import.meta.url))
const physicalPath = realpathSync.native ?? realpathSync

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function samePath(a: unknown, b: string): boolean {
  return typeof a === 'string' && isAbsolute(a) && relative(a, b) === ''
}

function readProfileFile(path: string): string {
  const info = lstatSync(path)
  if (!info.isFile() || info.size > 4 * 1024 * 1024 || !samePath(physicalPath(path), path)) throw new Error('unverified profile file')
  return readFileSync(path, 'utf8')
}

// Deliberately independent of the host's merged options and workspace cwd.
// This is an ownership check for one binding, not a startup invocation of doctor.
export function installedRecallVault(runtime: { pythonExe: string; packageDir: string; vault: string }): string | undefined {
  try {
    const env = process.env
    const configured = env.OPENCODE_CONFIG
    const root = configured ? dirname(configured) : env.OPENCODE_CONFIG_DIR
      || (env.XDG_CONFIG_HOME ? join(env.XDG_CONFIG_HOME, 'opencode') : join(homedir(), '.config', 'opencode'))
    if (!isAbsolute(root) || !isAbsolute(runtime.vault)) return undefined
    const state = join(root, '.symbiosis-brain-install')
    const journal = join(state, 'journal.json')
    if (lstatSync(journal, { throwIfNoEntry: false })) return undefined
    const receipt = record(JSON.parse(readProfileFile(join(state, 'receipt.json'))))
    if (receipt.schema !== 1 || !samePath(receipt.root, root) || !samePath(receipt.journal, journal)
      || !samePath(receipt.pythonExe, runtime.pythonExe) || !samePath(receipt.packageDir, runtime.packageDir)
      || !samePath(record(receipt.artifacts).serverPath, SERVER) || !Array.isArray(receipt.operations)) return undefined
    const jsonc = join(root, 'opencode.jsonc')
    const target = configured || (lstatSync(jsonc, { throwIfNoEntry: false }) ? jsonc : join(root, 'opencode.json'))
    const operations = receipt.operations.map(record).filter(op => op.kind === 'json' && samePath(op.target, target)
      && Array.isArray(op.path) && op.path[0] === 'plugin'
      && ((op.path.length === 2 && Number.isInteger(op.path[1]) && op.ownershipId === `${OWNER}:server`)
        || (op.path.length === 1 && !('beforeValue' in op))))
    // A repair retains the original array receipt alongside its current indexed entry.
    const indexed = operations.filter(op => (op.path as unknown[]).length === 2)
    const current = indexed.length ? indexed : operations
    if (current.length !== 1) return undefined
    const op = current[0]!
    const after = op.afterValue
    const tuple = (op.path as unknown[]).length === 2 ? after
      : Array.isArray(after) && after.length === 1 ? after[0] : undefined
    if (!Array.isArray(tuple) || tuple.length !== 2 || !samePath(tuple[0], dirname(SERVER))) return undefined
    const options = record(tuple[1])
    if (options.adapterId !== OWNER || options.enabled !== true || !samePath(options.python, runtime.pythonExe)
      || !samePath(options.tools, runtime.packageDir) || typeof options.vault !== 'string' || !isAbsolute(options.vault)) return undefined
    const config = validateHostConfig(readProfileFile(target))
    if (!Array.isArray(config.plugin)) return undefined
    const installed = config.plugin.filter(entry => Array.isArray(entry)
      ? samePath(entry[0], dirname(SERVER)) || record(entry[1]).adapterId === OWNER : samePath(entry, dirname(SERVER)))
    if (installed.length !== 1 || !isDeepStrictEqual(installed[0], tuple)) return undefined
    const vault = physicalPath(runtime.vault)
    return samePath(physicalPath(options.vault), vault) ? vault : undefined
  } catch {
    return undefined
  }
}

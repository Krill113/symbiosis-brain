import { applyEdits, createScanner, findNodeAtLocation, modify, parseTree, type ParseError } from 'jsonc-parser';
import { parseConfig, profileView, record } from './profile.ts';
export { parseConfig } from './profile.ts';

export interface JsonChange {
  path: (string | number)[];
  before: unknown;
  after: unknown;
  identity?: string;
  beforeIdentity?: string;
  afterIdentity?: string;
  afterContent?: string;
  baseContent?: string | null;
}

export class ConfigConflict extends Error {
  readonly path: (string | number)[];
  readonly reason: string;
  constructor(path: (string | number)[], reason: string) { super(`config-conflict:${path.join('.')}:${reason}`); this.path = path; this.reason = reason; }
}

function equal(a: unknown, b: unknown): boolean { return JSON.stringify(a) === JSON.stringify(b); }

function arrayIdentity(item: unknown, key: string | number | undefined): unknown {
  return Array.isArray(item) ? item[0] : key === 'plugins' ? record(item)?.package ?? item : item;
}

function resolvePath(root: unknown, path: (string | number)[], identity?: string): { parent: Record<string | number, unknown> | unknown[]; key: string | number; value: unknown } {
  let node: any = root;
  for (const part of path.slice(0, -1)) {
    if (node === null || typeof node !== 'object' || !Object.hasOwn(node, part)) throw new ConfigConflict(path, 'missing-parent');
    node = node[part];
  }
  let key = path[path.length - 1]!;
  if (Array.isArray(node) && identity) {
    const matches = node.flatMap((item, index) => arrayIdentity(item, path.at(-2)) === identity ? [index] : []);
    if (matches.length > 1) throw new ConfigConflict(path, 'array-identity-ambiguous');
    if (matches.length === 1) key = matches[0]!;
    else if (typeof key === 'number' && key > node.length) key = node.length;
  }
  return { parent: node, key, value: node && Object.hasOwn(node, key) ? node[key] : undefined };
}

export function applyJsonChange(text: string, change: JsonChange, direction: 'forward' | 'reverse', strict = true): string {
  const config = parseConfig(text);
  const identity = direction === 'forward' ? (change.beforeIdentity ?? change.identity) : (change.afterIdentity ?? change.identity);
  const { parent, key, value } = resolvePath(config, change.path, identity);
  const expected = direction === 'forward' ? change.before : change.after;
  const desired = direction === 'forward' ? change.after : change.before;
  if (equal(value, desired)) return text;
  if (direction === 'reverse' && expected === undefined && desired !== undefined && Array.isArray(parent)
    && identity && (change.path.at(-2) === 'plugin' || change.path.at(-2) === 'plugins')) {
    const path = change.path.slice(0, -1);
    const snapshot = change.afterContent === undefined ? undefined : resolvePath(parseConfig(change.afterContent), path).value;
    const index = change.path.at(-1);
    const identities = parent.map(item => arrayIdentity(item, path.at(-1)));
    // The historic index is a gap, not the current occupant. Only insert into the proven array postimage.
    if (!Array.isArray(snapshot) || !equal(parent, snapshot) || typeof index !== 'number' || index < 0 || index > parent.length
      || identities.includes(identity) || new Set(identities).size !== identities.length) throw new ConfigConflict(change.path, 'array-insertion-ambiguous');
    const array = findNodeAtLocation(parseTree(text, [], { allowTrailingComma: true })!, path)!;
    const next = array.children?.[index];
    const previous = array.children?.[index - 1];
    const source = change.baseContent;
    if (!source || !equal(resolvePath(parseConfig(source), change.path).value, desired))
      throw new ConfigConflict(change.path, 'array-original-ambiguous');
    const original = findNodeAtLocation(parseTree(source, [], { allowTrailingComma: true })!, change.path);
    if (!original) throw new ConfigConflict(change.path, 'array-original-missing');
    const encoded = source.slice(original.offset, original.offset + original.length);
    return applyEdits(text, [{ offset: next?.offset ?? (previous ? previous.offset + previous.length : array.offset + 1),
      length: 0, content: next ? `${encoded}, ` : previous ? `, ${encoded}` : encoded }]);
  }
  if (strict && !equal(value, expected)) throw new ConfigConflict(change.path, 'value-changed');
  if (Array.isArray(parent) && desired === undefined) {
    return removeArrayElement(text, change.path.slice(0, -1), Number(key));
  }
  const actualPath = [...change.path.slice(0, -1), key];
  const edits = modify(text, actualPath, desired, { formattingOptions: { insertSpaces: true, tabSize: 2, eol: text.includes('\r\n') ? '\r\n' : '\n' } });
  return applyEdits(text, edits);
}

function removeArrayElement(text: string, arrayPath: (string | number)[], index: number): string {
  const errors: ParseError[] = [];
  const tree = parseTree(text, errors, { allowTrailingComma: true, disallowComments: false });
  if (!tree || errors.length) throw new Error('invalid-config-during-array-remove');
  const array = findNodeAtLocation(tree, arrayPath);
  const item = array?.children?.[index];
  if (array?.type !== 'array' || !item) throw new ConfigConflict(arrayPath, 'array-identity-missing');
  const scanner = createScanner(text, true);
  scanner.setPosition(item.offset + item.length);
  const comma = () => { scanner.scan(); const offset = scanner.getTokenOffset(); return text[offset] === ',' ? offset : undefined; };
  let separator = comma();
  if (index > 0 && index === array.children!.length - 1) {
    const previous = array.children![index - 1]!;
    scanner.setPosition(previous.offset + previous.length);
    separator = comma();
    if (separator === undefined) throw new Error('invalid-array-separator');
  }
  return applyEdits(text, [{ offset: item.offset, length: item.length, content: '' },
    ...(separator === undefined ? [] : [{ offset: separator, length: 1, content: '' }])]);
}

export function validateHostConfig(text: string): Record<string, unknown> {
  const config = parseConfig(text);
  profileView(config);
  for (const key of ['command', 'commands']) {
    if (config[key] !== undefined && !record(config[key])) throw new Error('schema-invalid:command');
  }
  return config;
}

export function changeFromCurrent(text: string, path: (string | number)[], after: unknown, identity?: string, afterIdentity?: string): JsonChange {
  const config = parseConfig(text);
  const { parent, key, value } = resolvePath(config, path, identity);
  const actualPath = after === undefined && Array.isArray(parent) ? [...path.slice(0, -1), key] : path;
  return { path: actualPath, before: value, after, ...(identity ? { identity, beforeIdentity: identity } : {}), ...(afterIdentity ? { afterIdentity } : {}) };
}

export function isJsonChangeInstalled(text: string, change: JsonChange): boolean {
  try { return equal(resolvePath(parseConfig(text), change.path, change.identity).value, change.after); }
  catch { return false; }
}

export function isJsonChangeAtBefore(text: string, change: JsonChange): boolean {
  try { return equal(resolvePath(parseConfig(text), change.path, change.beforeIdentity ?? change.identity).value, change.before); }
  catch { return change.before === undefined && (change.path.length > 1); }
}

function nodeAtChange(text: string, change: JsonChange) {
  const errors: ParseError[] = [];
  const root = parseTree(text, errors, { allowTrailingComma: true, disallowComments: false });
  if (!root || errors.length) throw new ConfigConflict(change.path, 'invalid-config');
  const identity = change.afterIdentity ?? change.identity;
  if (identity) {
    const parent = findNodeAtLocation(root, change.path.slice(0, -1));
    if (parent?.type === 'array' && parent.children) {
      const resolved = resolvePath(parseConfig(text), change.path, identity);
      if (change.after === undefined && arrayIdentity(resolved.value, change.path.at(-2)) !== identity) return undefined;
      return parent.children[Number(resolved.key)];
    }
  }
  return findNodeAtLocation(root, change.path);
}

function commentsInNode(text: string, node: NonNullable<ReturnType<typeof nodeAtChange>>): string[] {
  const source = text.slice(node.offset, node.offset + node.length);
  const comments: string[] = [];
  let index = 0;
  while (index < source.length) {
    if (source[index] === '"') {
      index++;
      while (index < source.length) {
        if (source[index] === '\\') { index += 2; continue; }
        if (source[index] === '"') break;
        index++;
      }
    } else if (source[index] === '/' && source[index + 1] === '/') {
      const end = source.indexOf('\n', index + 2);
      comments.push(source.slice(index, end < 0 ? source.length : end));
      index = end < 0 ? source.length : end;
    } else if (source[index] === '/' && source[index + 1] === '*') {
      const close = source.indexOf('*/', index + 2);
      const end = close < 0 ? source.length : close + 2;
      comments.push(source.slice(index, end)); index = end;
    }
    index++;
  }
  return comments;
}

export function hasJsonChangeCommentDrift(installedText: string, currentText: string, change: JsonChange): boolean {
  try {
    const installed = nodeAtChange(installedText, change);
    const current = nodeAtChange(currentText, change);
    if (!installed || !current) return false;
    return JSON.stringify(commentsInNode(installedText, installed)) !== JSON.stringify(commentsInNode(currentText, current));
  } catch { return false; }
}

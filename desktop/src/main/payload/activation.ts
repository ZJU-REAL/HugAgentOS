// Atomic state files, staging directories and pruning.
import { readdir, rename, rm, stat } from 'node:fs/promises';
import path from 'node:path';
import { localServerStrings as S } from '../strings/index.ts';
import { attemptAsync } from '../util/errors.ts';
import { atomicWrite, atomicWriteJson, readOptional } from '../util/fs.ts';
import { type Layout, activePath, isDir, previousPath } from './layout.ts';
import type { ActiveRelease } from './validation.ts';

/** Fixed segment of staging names; `stagingPath` builds them and `pruneChildren` sweeps them. */
export const STAGING_MARKER = '.stage-';
/** A staging directory untouched this long is no longer being written. */
const ABANDONED_STAGING_MS = 60 * 60 * 1000;

let counter = 0n;
function nonce(): string {
  counter += 1n;
  return (process.hrtime.bigint() + counter).toString();
}

/** Message prefixes for the steps of an active.json / previous.json write. */
const STATE_STEPS = {
  createDir: S.createStateDirFailed, create: S.createStateFailed, write: S.writeStateFailed, rename: S.activateFailed,
};

/** Atomically replace a release state file. */
export function writeState(file: string, bytes: Uint8Array): void {
  atomicWrite(file, bytes, { prefixes: STATE_STEPS });
}

/** `writeState` of a release record as JSON. */
export function writeStateJson(file: string, value: unknown): void {
  atomicWriteJson(file, value, { prefixes: STATE_STEPS });
}

export function activate(layout: Layout, active: ActiveRelease): void {
  const current = readOptional(activePath(layout));
  if (current) writeState(previousPath(layout), current);
  writeStateJson(activePath(layout), active);
}

export function stagingPath(parent: string, id: string): string {
  return path.join(parent, `.${id}${STAGING_MARKER}${nonce()}`);
}

export async function commitDirectory(staged: string, destination: string): Promise<void> {
  if (isDir(destination) || (await statOrNull(destination))) {
    await removeTree(staged);
    return;
  }
  await attemptAsync(S.commitFailed, () => rename(staged, destination));
}

function statOrNull(target: string): Promise<import('node:fs').Stats | null> {
  return stat(target).catch(() => null);
}

/** rm -rf off the main thread; retries cover Windows scanners briefly holding a file. */
export function removeTree(target: string): Promise<void> {
  return rm(target, { recursive: true, force: true, maxRetries: 3 });
}

export async function isAbandoned(target: string, now = Date.now()): Promise<boolean> {
  const info = await statOrNull(target);
  if (!info) return false;
  const age = now - info.mtimeMs;
  return age >= ABANDONED_STAGING_MS;
}

export async function pruneChildren(root: string, keep: Set<string>): Promise<void> {
  let names: string[];
  try {
    names = await readdir(root);
  } catch {
    return;
  }
  for (const name of names) {
    if (keep.has(name)) continue;
    // Dot entries are in-flight temporaries; only staging leftovers nobody writes any more go.
    if (name.startsWith('.') && (!name.includes(STAGING_MARKER) || !(await isAbandoned(path.join(root, name))))) continue;
    await removeTree(path.join(root, name));
  }
}

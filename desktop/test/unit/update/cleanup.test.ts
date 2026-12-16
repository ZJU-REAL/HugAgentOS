import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { sweepStaleInstallers } from '../../../src/main/update/cleanup.ts';

test('only this app’s expired updater temp entries are removed', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'sweep-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const old = new Date(Date.now() - 2 * 3600_000);
  const make = (name: string, stale: boolean, folder = false) => {
    const path = join(dir, name);
    if (folder) mkdirSync(path); else writeFileSync(path, 'x');
    if (stale) utimesSync(path, old, old);
    return path;
  };
  const gone = make('ExampleAgent-1.0.6-updater-abc', true, true);
  const fresh = make('exampleagent-1.0.6-updater-new', false, true);
  const other = make('otherapp-1.0-updater-x', true);
  const unrelated = make('exampleagent-cache', true);
  await sweepStaleInstallers('exampleagent', dir);
  assert.equal(existsSync(gone), false);
  for (const kept of [fresh, other, unrelated]) assert.equal(existsSync(kept), true);
});

import assert from 'node:assert/strict';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { FetchError, fetchPackage, prune, staged, stagingKey, type Mode } from '../../../src/main/update/staging.ts';
import { tempDir } from '../_helpers.ts';
import { KEY, SIGNATURE } from './fixtures.ts';
import { serve, type PackageServer } from './server.ts';

const run = (s: PackageServer, dir: string, mode: Mode) =>
  fetchPackage({ url: s.url, signature: SIGNATURE, publicKey: KEY }, dir, 'k', mode);

test('resumes a partial package and promotes it after verification', async (t) => {
  const dir = tempDir(t, 'staging-');
  writeFileSync(join(dir, 'k.part'), 'te');
  const s = await serve(t, { kind: 'ranged', body: Buffer.from('test') });
  const pkg = await run(s, dir, { kind: 'foreground' });
  assert.equal(readFileSync(pkg, 'utf8'), 'test');
  assert.equal(pkg, join(dir, 'k.pkg'));
  assert.equal(existsSync(join(dir, 'k.part')), false);
  assert.deepEqual(s.seen, ['bytes=2-']);
});

test('restarts when the source ignores Range or cannot continue', async (t) => {
  // Ignored: one full answer; out of range: 416, then a full download.
  for (const [kind, requests] of [['ignore-range', 1], ['ranged', 2]] as const) {
    const dir = tempDir(t, 'staging-');
    writeFileSync(join(dir, 'k.part'), 'xxxx-stale');
    const s = await serve(t, { kind, body: Buffer.from('test') });
    assert.equal(readFileSync(await run(s, dir, { kind: 'foreground' }), 'utf8'), 'test', kind);
    assert.equal(s.seen.length, requests, kind);
  }
});

test('background downloads are throttled to 4 MiB/s and stop mid-transfer when preempted', async (t) => {
  const dir = tempDir(t, 'staging-');
  const s = await serve(t, { kind: 'ranged', body: Buffer.alloc(12 * 1024 * 1024) });
  const click = new AbortController();
  const started = Date.now();
  setTimeout(() => click.abort(), 400);
  await assert.rejects(run(s, dir, { kind: 'background', preempted: click.signal }), (error: FetchError) => error.kind === 'cancelled');
  assert.ok(Date.now() - started < 2000, 'cancelled promptly');
  const partial = readFileSync(join(dir, 'k.part')).length;
  assert.ok(partial > 0 && partial < 8 * 1024 * 1024, `kept partial bytes for resumption: ${partial}`);
});

test('staged files are keyed by offer and pruned to it', (t) => {
  const a = stagingKey('2.0.0', 'https://x/a.zip', 'sig');
  assert.equal(a.length, 32);
  assert.notEqual(a, stagingKey('2.0.0', 'https://x/a.zip', 'sig2'));
  assert.notEqual(a, stagingKey('2.0.1', 'https://x/a.zip', 'sig'));
  const dir = tempDir(t, 'staging-');
  for (const name of [`${a}.pkg`, 'old.pkg', 'old.part']) writeFileSync(join(dir, name), 'x');
  prune(dir, a);
  assert.equal(staged(dir, a), join(dir, `${a}.pkg`));
  assert.equal(readdirSync(dir).length, 1);
  prune(dir, null);
  assert.equal(staged(dir, a), null);
});

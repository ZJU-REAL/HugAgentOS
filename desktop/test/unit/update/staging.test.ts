import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { FetchError, contentRange, fetchPackage, prune, staged, stagingKey, type Mode } from '../../../src/main/update/staging.ts';
import { KEY, SIGNATURE } from './fixtures.ts';
import { serve, type PackageServer } from './server.ts';

function scratch(t: test.TestContext): string {
  const dir = mkdtempSync(join(tmpdir(), 'staging-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

async function server(t: test.TestContext, behaviour: Parameters<typeof serve>[0]): Promise<PackageServer> {
  const s = await serve(behaviour);
  t.after(() => s.close());
  return s;
}

const run = (s: PackageServer, dir: string, mode: Mode) =>
  fetchPackage({ url: s.url, signature: SIGNATURE, publicKey: KEY }, dir, 'k', mode);

const background = (): Mode => ({ kind: 'background', preempted: new AbortController().signal });

test('resumes a partial package and promotes it after verification', async (t) => {
  const dir = scratch(t);
  writeFileSync(join(dir, 'k.part'), 'te');
  const s = await server(t, { kind: 'ranged', body: Buffer.from('test') });
  const pkg = await run(s, dir, { kind: 'foreground' });
  assert.equal(readFileSync(pkg, 'utf8'), 'test');
  assert.equal(pkg, join(dir, 'k.pkg'));
  assert.equal(existsSync(join(dir, 'k.part')), false);
  assert.deepEqual(s.seen, [['bytes=2-', null]]);
});

test('restarts when the source ignores Range or cannot continue', async (t) => {
  let dir = scratch(t);
  writeFileSync(join(dir, 'k.part'), 'xxxx-stale');
  let s = await server(t, { kind: 'ignore-range', body: Buffer.from('test') });
  assert.equal(readFileSync(await run(s, dir, { kind: 'foreground' }), 'utf8'), 'test');

  dir = scratch(t);
  writeFileSync(join(dir, 'k.part'), 'xxxx-stale');
  s = await server(t, { kind: 'ranged', body: Buffer.from('test') });
  assert.equal(readFileSync(await run(s, dir, { kind: 'foreground' }), 'utf8'), 'test');
  assert.equal(s.seen.length, 2, '416 then a full download');
});

test('rejects a tampered package without keeping it', async (t) => {
  const dir = scratch(t);
  const s = await server(t, { kind: 'ranged', body: Buffer.from('tampered') });
  await assert.rejects(run(s, dir, background()), (error: FetchError) => error.kind === 'failed' && /签名/.test(error.message));
  assert.equal(readdirSync(dir).length, 0);
});

test('background requests are marked, verified and back off when the source is busy', async (t) => {
  const dir = scratch(t);
  const busy = await server(t, { kind: 'busy' });
  await assert.rejects(run(busy, dir, background()), (error: FetchError) => error.kind === 'busy');
  assert.deepEqual(busy.seen, [[null, 'background']]);
  const ok = await server(t, { kind: 'ranged', body: Buffer.from('test') });
  assert.equal(readFileSync(await run(ok, dir, background()), 'utf8'), 'test');
});

test('a user click preempts the background download', async (t) => {
  const dir = scratch(t);
  const s = await server(t, { kind: 'ranged', body: Buffer.from('test') });
  const click = new AbortController();
  click.abort();
  await assert.rejects(run(s, dir, { kind: 'background', preempted: click.signal }), (error: FetchError) => error.kind === 'cancelled');
  assert.equal(s.seen.length, 0);
});

test('background downloads are throttled to 4 MiB/s and stop mid-transfer when preempted', async (t) => {
  const dir = scratch(t);
  const s = await server(t, { kind: 'ranged', body: Buffer.alloc(12 * 1024 * 1024) });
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
  const dir = scratch(t);
  for (const name of [`${a}.pkg`, 'old.pkg', 'old.part']) writeFileSync(join(dir, name), 'x');
  prune(dir, a);
  assert.equal(staged(dir, a), join(dir, `${a}.pkg`));
  assert.equal(readdirSync(dir).length, 1);
  prune(dir, null);
  assert.equal(staged(dir, a), null);
});

test('content range parsing', () => {
  assert.deepEqual(contentRange('bytes 2-3/4'), [2, 4]);
  assert.deepEqual(contentRange('bytes 2-3/*'), [2, null]);
  assert.equal(contentRange('items 2-3/4'), null);
  assert.equal(contentRange(null), null);
});

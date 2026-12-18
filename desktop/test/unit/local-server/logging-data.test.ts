// Log rotation and log tail (the data-dir migration is tested with config/paths.ts).
import assert from 'node:assert/strict';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { RotatingLog, tailFile } from '../../../src/main/local-server/logging.ts';
import { tempDir } from '../payload/fixtures.ts';

test('service log rotates while running and keeps one generation', async (t) => {
  const dir = tempDir(t, 'log-rotate');
  const file = path.join(dir, 'server.log');
  const log = await RotatingLog.open(file, 64);
  await log.append(Buffer.alloc(40, 'a'));
  assert.equal(existsSync(`${file}.1`), false, 'no rotation below the limit');
  await log.append(Buffer.alloc(40, 'b'));
  assert.equal(readFileSync(`${file}.1`).length, 80, 'the previous generation holds everything written');
  assert.equal(readFileSync(file).length, 0, 'the current file starts from zero');
  await log.append(Buffer.alloc(40, 'c'));
  assert.equal(readFileSync(file).length, 40, 'writing continues after rotation');
  await new Promise<void>((resolve) => log.end(resolve));
});

test('an oversized log rotates when opened', async (t) => {
  const dir = tempDir(t, 'log-open');
  const file = path.join(dir, 'server.log');
  writeFileSync(file, Buffer.alloc(100));
  const log = await RotatingLog.open(file, 64);
  assert.equal(readFileSync(`${file}.1`).length, 100);
  assert.equal(readFileSync(file).length, 0);
  await new Promise<void>((resolve) => log.end(resolve));
});

test('log tail keeps only recent lines', (t) => {
  const dir = tempDir(t, 'tail');
  const file = path.join(dir, 'tail.log');
  writeFileSync(file, 'one\ntwo\nthree\n');
  assert.deepEqual(tailFile(file, 2), ['two', 'three']);
  // Larger than the first read window: only whole trailing lines come back.
  writeFileSync(file, Array.from({ length: 20_000 }, (_, i) => `line-${String(i).padStart(6, '0')}\n`).join(''));
  assert.deepEqual(tailFile(file, 3), ['line-019997', 'line-019998', 'line-019999']);
  const wide = tailFile(file, 15_000);
  assert.equal(wide.length, 15_000);
  assert.equal(wide[0], 'line-005000');
  assert.deepEqual(tailFile(path.join(dir, 'missing.log'), 3), []);
});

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
  await new Promise<void>((resolve) => log.end(resolve));
  writeFileSync(file, Buffer.alloc(100));
  const reopened = await RotatingLog.open(file, 64);
  assert.equal(readFileSync(`${file}.1`).length, 100, 'an oversized log rotates when opened');
  await new Promise<void>((resolve) => reopened.end(resolve));
});

test('log tail keeps only recent lines', (t) => {
  const dir = tempDir(t, 'tail');
  const file = path.join(dir, 'tail.log');
  writeFileSync(file, 'one\ntwo\nthree\n');
  assert.deepEqual(tailFile(file, 2), ['two', 'three']);
  // Larger than the first read window: only whole trailing lines come back.
  writeFileSync(file, Array.from({ length: 20_000 }, (_, i) => `line-${String(i).padStart(6, '0')}\n`).join(''));
  assert.deepEqual(tailFile(file, 3), ['line-019997', 'line-019998', 'line-019999']);
  assert.deepEqual(tailFile(path.join(dir, 'missing.log'), 3), []);
});

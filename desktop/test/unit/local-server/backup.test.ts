// Local server data backup and restore.
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { backupLocalData, pruneDataBackups, restoreLocalData, restoreLocalDataWith } from '../../../src/main/local-server/backup.ts';
import { tempDir } from '../payload/fixtures.ts';

function write(root: string, name: string, contents: string | Uint8Array): void {
  const file = path.join(root, name);
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, contents);
}
const read = (root: string, name: string): Buffer => readFileSync(path.join(root, name));

test('upgrade backup restores databases and removes new wal files', async (t) => {
  const base = tempDir(t, 'data-backup');
  const data = path.join(base, 'data');
  write(data, 'milvus.db', 'vectors before');
  write(data, 'storage/applications.sqlite', 'application before');
  write(data, 'storage/applications.sqlite-wal', 'original wal');
  const backup = await backupLocalData(data, path.join(base, 'installed', 'backups'));
  assert.ok(backup);
  write(data, 'milvus.db', 'vectors after');
  write(data, 'storage/applications.sqlite', 'application after');
  write(data, 'storage/applications.sqlite-shm', 'new shm');
  await restoreLocalData(data, backup);
  assert.equal(read(data, 'storage/applications.sqlite').toString(), 'application before');
  assert.equal(read(data, 'storage/applications.sqlite-wal').toString(), 'original wal');
  assert.equal(existsSync(path.join(data, 'storage/applications.sqlite-shm')), false);
  assert.equal(read(data, 'milvus.db').toString(), 'vectors before');
});

test('nothing to back up yields no snapshot; pruning keeps the newest three', async (t) => {
  const backups = tempDir(t, 'backup-prune');
  assert.equal(await backupLocalData(path.join(backups, 'data'), backups), null);
  for (let index = 0; index < 5; index += 1) mkdirSync(path.join(backups, `backup-${index}`));
  await pruneDataBackups(backups);
  assert.deepEqual(readdirSync(backups).sort(), ['backup-2', 'backup-3', 'backup-4']);
});

test('upgrade rollback restores complete vector store and retains failed contents', async (t) => {
  const temp = tempDir(t, 'vector');
  const data = path.join(temp, 'data');
  write(data, 'milvus.db/manifest.json', 'original manifest');
  write(data, 'milvus.db/collections/memory/segments/0.bin', Uint8Array.from([0, 255, 17]));
  write(data, 'data.db', 'original users');
  write(data, 'storage/unrelated.txt', 'untouched');
  const backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  write(data, 'milvus.db/manifest.json', 'modified manifest');
  write(data, 'milvus.db/collections/memory/segments/0.bin', 'modified vector');
  write(data, 'milvus.db/collections/memory/segments/1.bin', 'new vector');
  write(data, 'data.db', 'modified users');
  write(data, 'data.db-wal', 'new wal');
  await restoreLocalData(data, backup);
  assert.equal(read(data, 'milvus.db/manifest.json').toString(), 'original manifest');
  assert.deepEqual([...read(data, 'milvus.db/collections/memory/segments/0.bin')], [0, 255, 17]);
  assert.equal(existsSync(path.join(data, 'milvus.db/collections/memory/segments/1.bin')), false);
  assert.equal(existsSync(path.join(data, 'data.db-wal')), false);
  assert.equal(read(data, 'data.db').toString(), 'original users');
  assert.equal(read(data, 'storage/unrelated.txt').toString(), 'untouched');
  const displaced = readdirSync(data).find((name) => name.startsWith('.rollback-displaced-'));
  assert.ok(displaced);
  assert.equal(read(path.join(data, displaced), 'milvus.db/collections/memory/segments/1.bin').toString(), 'new vector');
  assert.equal(read(path.join(data, displaced), 'data.db-wal').toString(), 'new wal');
});

test('incomplete or traversing manifest cannot modify live memory', async (t) => {
  const temp = tempDir(t, 'manifest');
  const data = path.join(temp, 'data');
  const backup = path.join(temp, 'backup');
  write(data, 'milvus.db/manifest.json', 'original');
  write(temp, 'outside', 'outside');
  for (const manifest of [
    '{"schema":1,"files":["data.db","milvus.db"]}',
    '{"schema":1,"files":["../outside"]}',
    '{"schema":1,"files":["milvus.db","milvus.db"]}',
  ]) {
    write(backup, 'backup.json', manifest);
    await assert.rejects(() => restoreLocalData(data, backup));
    assert.equal(read(data, 'milvus.db/manifest.json').toString(), 'original');
  }
});

test('vector symlinks in source snapshot and live destination are rejected', { skip: process.platform === 'win32' }, async (t) => {
  const temp = tempDir(t, 'links');
  const data = path.join(temp, 'data');
  const outside = path.join(temp, 'outside');
  write(outside, 'manifest.json', 'outside');
  mkdirSync(data, { recursive: true });
  symlinkSync(outside, path.join(data, 'milvus.db'));
  await assert.rejects(() => backupLocalData(data, path.join(temp, 'backups')), /数据备份不允许链接或重解析点/);
  rmSync(path.join(data, 'milvus.db'));
  write(data, 'milvus.db/manifest.json', 'original');
  const backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  symlinkSync(outside, path.join(data, 'milvus.db/redirect'));
  await assert.rejects(() => restoreLocalData(data, backup));
  rmSync(path.join(data, 'milvus.db/redirect'));
  symlinkSync(outside, path.join(backup, 'milvus.db/redirect'));
  await assert.rejects(() => restoreLocalData(data, backup));
  assert.equal(read(outside, 'manifest.json').toString(), 'outside');
  assert.equal(read(data, 'milvus.db/manifest.json').toString(), 'original');
});

test('failed publication reverses completed database and vector moves', async (t) => {
  const temp = tempDir(t, 'publication');
  const data = path.join(temp, 'data');
  write(data, 'data.db', 'before users');
  write(data, 'data.db-wal', 'before wal');
  write(data, 'milvus.db/manifest.json', 'before memory');
  const backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  write(data, 'data.db', 'upgrade users');
  write(data, 'data.db-wal', 'upgrade wal');
  write(data, 'data.db-shm', 'upgrade shm');
  write(data, 'milvus.db/manifest.json', 'upgrade memory');
  write(data, 'milvus.db/new.bin', 'upgrade vector');
  let faulted = false;
  await assert.rejects(
    () => restoreLocalDataWith(data, backup, (source, destination) => {
      if (!faulted && destination === path.join(data, 'milvus.db')) {
        faulted = true;
        throw new Error('injected publication failure');
      }
      renameSync(source, destination);
    }),
    /已撤销恢复/,
  );
  assert.ok(faulted);
  assert.ok(readdirSync(data).every((name) => !name.startsWith('.')));
  for (const [name, expected] of [
    ['data.db', 'upgrade users'], ['data.db-wal', 'upgrade wal'], ['data.db-shm', 'upgrade shm'],
    ['milvus.db/manifest.json', 'upgrade memory'], ['milvus.db/new.bin', 'upgrade vector'],
  ] as const) {
    assert.equal(read(data, name).toString(), expected);
  }
  assert.equal(read(backup, 'data.db').toString(), 'before users');
});

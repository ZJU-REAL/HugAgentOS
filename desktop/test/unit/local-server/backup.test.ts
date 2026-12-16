// Local server data backup and restore.
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { backupLocalData, MAX_DATA_BACKUPS, pruneDataBackups, restoreLocalData, restoreLocalDataWith } from '../../../src/main/local-server/backup.ts';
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
  write(data, 'data.db', 'before');
  write(data, 'milvus.db', 'vectors before');
  write(data, 'storage/applications.sqlite', 'application before');
  write(data, 'storage/applications.sqlite-wal', 'original wal');
  const backup = await backupLocalData(data, path.join(base, 'installed', 'backups'));
  assert.ok(backup);
  write(data, 'data.db', 'after');
  write(data, 'data.db-wal', 'new wal');
  write(data, 'storage/applications.sqlite', 'application after');
  write(data, 'storage/applications.sqlite-shm', 'new shm');
  await restoreLocalData(data, backup);
  assert.equal(read(data, 'storage/applications.sqlite').toString(), 'application before');
  assert.equal(read(data, 'storage/applications.sqlite-wal').toString(), 'original wal');
  assert.equal(existsSync(path.join(data, 'storage/applications.sqlite-shm')), false);
  assert.equal(read(data, 'data.db').toString(), 'before');
  assert.equal(read(data, 'milvus.db').toString(), 'vectors before');
  assert.equal(existsSync(path.join(data, 'data.db-wal')), false);
});

test('nothing to back up yields no snapshot', async (t) => {
  const base = tempDir(t, 'empty-backup');
  assert.equal(await backupLocalData(path.join(base, 'data'), path.join(base, 'backups')), null);
});

test('only three successful upgrade backups are retained', async (t) => {
  const backups = tempDir(t, 'backup-prune');
  for (let index = 0; index < 5; index += 1) mkdirSync(path.join(backups, `backup-${index}`));
  await pruneDataBackups(backups);
  assert.deepEqual(readdirSync(backups).sort(), ['backup-2', 'backup-3', 'backup-4']);
  assert.equal(readdirSync(backups).length, MAX_DATA_BACKUPS);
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
  assert.deepEqual([...read(backup, 'milvus.db/collections/memory/segments/0.bin')], [0, 255, 17]);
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

test('rollback removes new store from live data without deleting it', async (t) => {
  const temp = tempDir(t, 'new-store');
  const data = path.join(temp, 'data');
  write(data, 'data.db', 'before');
  const backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  write(data, 'milvus.db/manifest.json', 'new store');
  await restoreLocalData(data, backup);
  assert.equal(existsSync(path.join(data, 'milvus.db')), false);
  assert.ok(readdirSync(data).some((name) => existsSync(path.join(data, name, 'milvus.db/manifest.json'))));
});

test('incomplete or traversing manifest cannot modify live memory', async (t) => {
  const temp = tempDir(t, 'manifest');
  const data = path.join(temp, 'data');
  const backup = path.join(temp, 'backup');
  write(data, 'milvus.db/manifest.json', 'original');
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

test('ordinary file store and empty directories are preserved', async (t) => {
  const temp = tempDir(t, 'file-store');
  const data = path.join(temp, 'data');
  write(data, 'milvus.db', 'existing store');
  let backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  write(data, 'milvus.db', 'changed');
  await restoreLocalData(data, backup);
  assert.equal(read(data, 'milvus.db').toString(), 'existing store');
  rmSync(path.join(data, 'milvus.db'));
  mkdirSync(path.join(data, 'milvus.db/empty'), { recursive: true });
  backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  await restoreLocalData(data, backup);
  assert.ok(existsSync(path.join(data, 'milvus.db/empty')));
});

test('failed publication reverses completed database and vector moves', async (t) => {
  const temp = tempDir(t, 'publication');
  const data = path.join(temp, 'data');
  write(data, 'data.db', 'before users');
  write(data, 'data.db-wal', 'before wal');
  write(data, 'milvus.db/manifest.json', 'before memory');
  const backup = await backupLocalData(data, path.join(temp, 'backups'));
  assert.ok(backup);
  const snapshot = read(backup, 'backup.json');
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
  assert.deepEqual(read(backup, 'backup.json'), snapshot);
  assert.equal(read(backup, 'data.db').toString(), 'before users');
  assert.equal(read(backup, 'milvus.db/manifest.json').toString(), 'before memory');
  assert.equal(existsSync(path.join(backup, 'milvus.db/new.bin')), false);
});

test('an unreadable backup manifest names the read or parse step', async (t) => {
  const temp = tempDir(t, 'manifest-steps');
  const data = path.join(temp, 'data');
  const backup = path.join(temp, 'backup');
  mkdirSync(backup, { recursive: true });
  await assert.rejects(() => restoreLocalData(data, backup), /^Error: 读取数据备份清单失败：/);
  write(backup, 'backup.json', '{not json');
  await assert.rejects(() => restoreLocalData(data, backup), /^Error: 解析数据备份清单失败：/);
});

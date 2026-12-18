// Workbench platform: permission gate, ops, limits, error codes, no-store, grant sweep.
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, readdirSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import {
  createWorkbenchPlatform,
  decodeBase64,
  parseInput,
  permitted,
  validFileName,
  type WorkbenchInput,
} from '../../../src/main/workbench/index.ts';
import { readSnapshot } from '../../../src/main/workbench/files.ts';
import { WORKBENCH_FILE_MAX_BYTES } from '../../../src/main/constants.ts';
import { FakeSession, FakeShell, request, startHarness } from '../proxy/helpers.ts';

test('null origin and other listeners cannot use native', () => {
  const headers: Record<string, string> = {
    origin: 'http://127.0.0.1:1234',
    'sec-fetch-site': 'same-origin',
    'content-type': 'application/json',
    'x-workbench-native': 'trusted',
  };
  assert.ok(permitted(headers, 1234, 'trusted'));
  assert.ok(!permitted(headers, 1235, 'trusted'));
  assert.ok(!permitted({ ...headers, 'x-workbench-native': 'other' }, 1234, 'trusted'));
  // Stricter than the proxy routes: localhost and charset-qualified types are not accepted.
  assert.ok(!permitted({ ...headers, origin: 'http://localhost:1234' }, 1234, 'trusted'));
  assert.ok(!permitted({ ...headers, 'content-type': 'application/json; charset=utf-8' }, 1234, 'trusted'));
  assert.ok(!permitted({ ...headers, origin: 'null' }, 1234, 'trusted'));
});

function platform(session = new FakeSession(), shell = new FakeShell(), extra = {}) {
  const wb = createWorkbenchPlatform({
    shell,
    epoch: () => session.epoch.current(),
    sessionCurrent: (e) => session.epoch.current() === e && session.active,
    onSessionChange: (l) => session.onChange(l),
    port: () => 1,
    logout: async () => {},
    ...extra,
  });
  const run = (input: Partial<WorkbenchInput>) =>
    wb.operate(session.epoch.current(), { op: '', requestId: '', url: '', handle: '', name: '', content: '', ...input });
  const code = async (input: Partial<WorkbenchInput>) => {
    try {
      await run(input);
      return 'ok';
    } catch (error) {
      return (error as { code: string }).code;
    }
  };
  return { wb, run, code, session, shell };
}

test('inputs: op required, unknown fields refused, other fields strings', () => {
  assert.deepEqual(parseInput({ op: 'cancel', requestId: 'a' }), { op: 'cancel', requestId: 'a', url: '', handle: '', name: '', content: '' });
  assert.equal(parseInput({ requestId: 'a' }), null);
  assert.equal(parseInput({ op: 'cancel', extra: 1 }), null);
  assert.equal(parseInput({ op: 'cancel', url: 3 }), null);
  assert.equal(parseInput([]), null);
});

test('cancel validates ids and is bounded', async () => {
  const { code } = platform();
  assert.equal(await code({ op: 'cancel', requestId: 'xyz' }), 'invalid_params');
  for (let i = 0; i < 128; i++) assert.equal(await code({ op: 'cancel', requestId: i.toString(16).padStart(32, 'A') }), 'ok');
  assert.equal(await code({ op: 'cancel', requestId: 'f'.repeat(32) }), 'resource_limit');
});

test('cancelled requests and stale sessions fail with their codes', async () => {
  const p = platform();
  await p.run({ op: 'cancel', requestId: 'a'.repeat(32) });
  assert.equal(await p.code({ op: 'pickFile', requestId: 'a'.repeat(32) }), 'cancelled');
  assert.equal(await p.code({ op: 'bogus' }), 'unknown_method');
  p.session.active = false;
  assert.equal(await p.code({ op: 'pickFile' }), 'session_changed');
});

test('logout calls the session logout and reports cleared', async () => {
  let called = 0;
  const p = platform(new FakeSession(), new FakeShell(), { logout: async () => { called += 1; } });
  assert.deepEqual(await p.run({ op: 'logout' }), { cleared: true });
  assert.equal(called, 1);
});

test('openExternal validates the URL, asks first and opens only on approval', async () => {
  const p = platform();
  for (const url of ['file:///etc/passwd', 'javascript:alert(1)', 'https://user:pw@example.com/', 'not a url', `https://e.com/${'a'.repeat(4100)}`]) {
    assert.equal(await p.code({ op: 'openExternal', url }), 'invalid_url', url);
  }
  p.shell.confirmAnswer = false;
  assert.equal(await p.code({ op: 'openExternal', url: 'https://example.com' }), 'cancelled');
  p.shell.confirmAnswer = true;
  assert.equal(await p.run({ op: 'openExternal', url: 'https://example.com' }), null);
  assert.deepEqual(p.shell.opened, ['https://example.com/']);
  assert.deepEqual(p.shell.confirms.at(-1), ['Open external link', 'https://example.com/', 'OK', 'Cancel']);
});

test('one native dialog at a time', async () => {
  const p = platform();
  let open!: () => void;
  p.shell.gate = new Promise((resolve) => { open = resolve; });
  const first = p.run({ op: 'pickFile' });
  assert.equal(await p.code({ op: 'pickFile' }), 'concurrency_limit');
  open();
  assert.equal(await first, null);
});

test('pickFile grants a snapshot that readFile returns and releaseFile drops', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'wb-'));
  const file = path.join(dir, 'notes.txt');
  writeFileSync(file, 'hello');
  const p = platform();
  p.shell.openResult = [file];
  const granted = (await p.run({ op: 'pickFile' })) as { handle: string; name: string; size: number };
  assert.equal(granted.name, 'notes.txt');
  assert.equal(granted.size, 5);
  assert.match(granted.handle, /^[0-9a-f]{64}$/);
  assert.deepEqual(p.shell.dialogs.at(-1), { title: 'Select a file for this application' });
  assert.deepEqual(await p.run({ op: 'readFile', handle: granted.handle }), { content: Buffer.from('hello').toString('base64') });
  assert.equal(await p.run({ op: 'releaseFile', handle: granted.handle }), null);
  assert.equal(await p.code({ op: 'readFile', handle: granted.handle }), 'permission_denied');
  p.shell.openResult = null;
  assert.equal(await p.run({ op: 'pickFile' }), null);
});

test('an account change drops every grant at once', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'wb-'));
  writeFileSync(path.join(dir, 'a'), 'a');
  const p = platform();
  p.shell.openResult = [path.join(dir, 'a')];
  const { handle } = (await p.run({ op: 'pickFile' })) as { handle: string };
  p.session.epoch.bump();
  assert.equal(await p.code({ op: 'readFile', handle }), 'permission_denied');
});

test('grant limits: 64 handles, 32 MiB in total', async () => {
  const p = platform(new FakeSession(), new FakeShell(), { readFile: async () => Buffer.alloc(WORKBENCH_FILE_MAX_BYTES) });
  p.shell.openResult = ['/x/big.bin'];
  for (let i = 0; i < 4; i++) await p.run({ op: 'pickFile' });
  assert.equal(await p.code({ op: 'pickFile' }), 'resource_limit');
  const q = platform(new FakeSession(), new FakeShell(), { readFile: async () => Buffer.from('x') });
  q.shell.openResult = ['/x/small'];
  for (let i = 0; i < 64; i++) await q.run({ op: 'pickFile' });
  assert.equal(await q.code({ op: 'pickFile' }), 'resource_limit');
});

test('snapshots refuse symbolic links', async (t) => {
  const dir = mkdtempSync(path.join(tmpdir(), 'wb-'));
  const link = path.join(dir, 'link');
  const target = path.join(dir, 'real');
  writeFileSync(target, 'x');
  try {
    symlinkSync(target, link, 'file');
  } catch (error) {
    if (process.platform === 'win32' && (error as NodeJS.ErrnoException).code === 'EPERM') {
      t.skip('This Windows account cannot create file symlinks');
      return;
    }
    throw error;
  }
  await assert.rejects(readSnapshot(link), { code: 'permission_denied' });
});

test('snapshots refuse directories and files over 8 MiB', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'wb-'));
  writeFileSync(path.join(dir, 'real'), 'x');
  writeFileSync(path.join(dir, 'big'), Buffer.alloc(WORKBENCH_FILE_MAX_BYTES + 1));
  assert.deepEqual(await readSnapshot(path.join(dir, 'real')), Buffer.from('x'));
  // Reads are sized from the stat: an empty file and one at the limit come back whole.
  writeFileSync(path.join(dir, 'empty'), '');
  writeFileSync(path.join(dir, 'limit'), Buffer.alloc(WORKBENCH_FILE_MAX_BYTES, 7));
  assert.equal((await readSnapshot(path.join(dir, 'empty'))).length, 0);
  assert.deepEqual(await readSnapshot(path.join(dir, 'limit')), Buffer.alloc(WORKBENCH_FILE_MAX_BYTES, 7));
  await assert.rejects(readSnapshot(dir), { code: 'permission_denied' });
  await assert.rejects(readSnapshot(path.join(dir, 'big')), { code: 'file_too_large' });
  await assert.rejects(readSnapshot(path.join(dir, 'missing')), { code: 'permission_denied' });
});

test('saveFile validates the name and content, then writes atomically', async () => {
  for (const name of ['', '  ', '.', '..', 'a/b', 'a\\b', 'c:x', 'bell\u0007', 'x'.repeat(201), '名'.repeat(67)]) {
    assert.ok(!validFileName(name), JSON.stringify(name));
  }
  assert.ok(validFileName('report (1).pdf'));
  assert.deepEqual(decodeBase64('aGk='), Buffer.from('hi'));
  assert.equal(decodeBase64('aGk'), null);
  assert.equal(decodeBase64('aGl='), null, 'non-canonical trailing bits');
  assert.deepEqual(decodeBase64(''), Buffer.alloc(0));
  // Same answers as decoding and re-encoding the whole input.
  const reference = (content: string): Buffer | null => {
    if (!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(content)) return null;
    const bytes = Buffer.from(content, 'base64');
    return bytes.toString('base64') === content ? bytes : null;
  };
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  for (const last of alphabet) {
    for (const content of [`aGk${last}`, `aG${last}=`, `a${last}==`, `QUJD${last}A==`, `QUJD${last}${last}${last}=`]) {
      assert.deepEqual(decodeBase64(content), reference(content), content);
    }
  }

  const dir = mkdtempSync(path.join(tmpdir(), 'wb-'));
  const p = platform();
  assert.equal(await p.code({ op: 'saveFile', name: 'a/b', content: '' }), 'invalid_params');
  assert.equal(await p.code({ op: 'saveFile', name: 'a.txt', content: 'not base64!' }), 'invalid_params');
  assert.equal(await p.code({ op: 'saveFile', name: 'a.txt', content: 'A'.repeat(Math.floor((WORKBENCH_FILE_MAX_BYTES + 2) / 3) * 4 + 4) }), 'file_too_large');
  p.shell.saveResult = null;
  assert.equal(await p.run({ op: 'saveFile', name: 'a.txt', content: 'aGk=' }), null);
  p.shell.saveResult = path.join(dir, 'a.txt');
  assert.deepEqual(await p.run({ op: 'saveFile', name: 'a.txt', content: 'aGk=' }), { saved: true });
  assert.equal(readFileSync(path.join(dir, 'a.txt'), 'utf8'), 'hi');
  assert.deepEqual(p.shell.dialogs.at(-1), { title: 'Save application file', defaultPath: 'a.txt' });
  assert.deepEqual(readdirSync(dir), ['a.txt'], 'no temporary file left behind');
});

test('the HTTP route: gate, body parsing, codes and no-store', async () => {
  const h = await startHarness({ logout: async () => {} });
  try {
    const url = `${h.base}/__desktop/workbench/platform`;
    const good = { origin: h.origin, 'sec-fetch-site': 'same-origin', 'content-type': 'application/json', 'x-workbench-native': h.proxy.workbenchKey! };
    const denied = await request(url, { method: 'POST', headers: { ...good, 'x-workbench-native': 'nope' }, body: '{"op":"logout"}' });
    assert.equal(denied.status, 403);
    assert.deepEqual(JSON.parse(denied.body.toString()), { code: 'permission_denied' });
    assert.equal(denied.headers['cache-control'], undefined);
    // Body failures carry a code the SPA can read, like the operations.
    for (const [body, status, code] of [
      ['{', 400, 'invalid_params'],
      ['{"op":"x","y":1}', 422, 'invalid_params'],
      [Buffer.alloc(12 * 1024 * 1024 + 1, 32), 413, 'file_too_large'],
    ] as const) {
      const response = await request(url, { method: 'POST', headers: good, body });
      assert.equal(response.status, status);
      assert.deepEqual(JSON.parse(response.body.toString()), { code });
    }
    const failed = await request(url, { method: 'POST', headers: good, body: '{"op":"bogus"}' });
    assert.equal(failed.status, 400);
    assert.deepEqual(JSON.parse(failed.body.toString()), { code: 'unknown_method' });
    assert.equal(failed.headers['cache-control'], 'no-store');
    const ok = await request(url, { method: 'POST', headers: good, body: '{"op":"logout"}' });
    assert.equal(ok.status, 200);
    assert.deepEqual(JSON.parse(ok.body.toString()), { cleared: true });
    assert.equal(ok.headers['cache-control'], 'no-store');
    const nothing = await request(url, { method: 'POST', headers: good, body: `{"op":"cancel","requestId":"${'a'.repeat(32)}"}` });
    assert.equal(nothing.body.toString(), 'null');
  } finally {
    await h.proxy.close();
  }
});

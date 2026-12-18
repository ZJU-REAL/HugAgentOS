// Runtime download: resume, ordered sources, verification.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import path from 'node:path';
import test from 'node:test';
import { fetchRuntime, runtimeSources, runtimeUrl } from '../../../src/main/local-server/runtime-download.ts';
import type { RuntimeDownload } from '../../../src/main/payload/index.ts';
import { tempDir } from '../payload/fixtures.ts';

/** Minimal release server: `/missing/...` is 404, everything else serves `body` with Range. */
async function serve(t: test.TestContext, body: Buffer): Promise<{ base: string; ranged: () => number }> {
  let ranged = 0;
  const server = http.createServer((request, response) => {
    if (request.url?.startsWith('/missing/')) {
      response.writeHead(404, { 'content-length': 0 }).end();
      return;
    }
    const start = /^bytes=(\d+)-$/.exec(String(request.headers.range ?? ''))?.[1];
    if (start !== undefined && Number(start) >= body.length) {
      response.writeHead(416, { 'content-length': 0, 'content-range': `bytes */${body.length}` }).end();
      return;
    }
    if (start !== undefined) {
      ranged += 1;
      const part = body.subarray(Number(start));
      response.writeHead(206, { 'content-length': part.length, 'content-range': `bytes ${start}-${body.length - 1}/${body.length}` });
      response.end(part);
      return;
    }
    response.writeHead(200, { 'content-length': body.length }).end(body);
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  return { base: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, ranged: () => ranged };
}

function downloadInto(dir: string, body: Buffer): RuntimeDownload {
  return {
    name: 'runtime-test.tar.gz',
    sha256: createHash('sha256').update(body).digest('hex'),
    archiveSize: body.length,
    unpackedSize: 0,
    destination: path.join(dir, '.runtime.stage-download'),
  };
}

test('sources keep order and drop blank or duplicate bases', () => {
  assert.deepEqual(
    runtimeSources(['https://cloud.example.com/', '', 'https://cloud.example.com', '  http://release.example.com  ', 'not-a-url']),
    ['https://cloud.example.com', 'http://release.example.com'],
  );
});

test('downloads from the first source that has the runtime and resumes', async (t) => {
  const body = Buffer.from('runtime archive bytes for the slim update package');
  const server = await serve(t, body);
  const dir = tempDir(t, 'resume');
  const download = downloadInto(dir, body);
  // An interrupted earlier attempt left the first bytes behind.
  writeFileSync(download.destination, body.subarray(0, 10));
  let seen = 0;
  const result = await fetchRuntime([`${server.base}/missing`, server.base], download, (received) => (seen = received), () => false);
  assert.equal(result.file, download.destination);
  assert.deepEqual(readFileSync(result.file), body);
  // The digest covers the resumed prefix too: the installer relies on it instead of re-hashing.
  assert.equal(result.sha256, download.sha256);
  assert.equal(seen, body.length);
  assert.equal(server.ranged(), 1);
});

test('a fresh download reports the streamed digest; an already complete partial file is hashed', async (t) => {
  const body = Buffer.from('a complete runtime archive');
  const server = await serve(t, body);
  const dir = tempDir(t, 'digest');
  const download = downloadInto(dir, body);
  assert.deepEqual(await fetchRuntime([server.base], download, () => {}, () => false), { file: download.destination, sha256: download.sha256 });
  assert.equal(server.ranged(), 0);
  // A finished file left behind: the range request is answered with 416 and the file itself is verified.
  writeFileSync(download.destination, body);
  const complete = { ...download, archiveSize: body.length + 1 };
  const result = await fetchRuntime([`${server.base}/full`], complete, () => {}, () => false);
  assert.equal(result.sha256, download.sha256);
});

test('a download that fails verification is discarded', async (t) => {
  const body = Buffer.from('tampered runtime');
  const server = await serve(t, body);
  const dir = tempDir(t, 'verify');
  const download = { ...downloadInto(dir, body), sha256: '0'.repeat(64) };
  await assert.rejects(fetchRuntime([server.base], download, () => {}, () => false), /校验失败/);
  assert.equal(existsSync(download.destination), false);
});

test('no source with the runtime points to the full installer', async (t) => {
  const server = await serve(t, Buffer.alloc(0));
  const dir = tempDir(t, 'missing');
  const download = downloadInto(dir, Buffer.from('x'));
  await assert.rejects(fetchRuntime([`${server.base}/missing`], download, () => {}, () => false), /完整安装包/);
  await assert.rejects(fetchRuntime([], download, () => {}, () => false), /完整安装包/);
});

test('runtime url uses the public download route', () => {
  assert.equal(runtimeUrl('https://x.example.com', 'runtime-a-b.tar.gz'), 'https://x.example.com/api/v1/desktop/download/runtime-a-b.tar.gz');
});

test('a destination that cannot be written reports the write step', { skip: process.platform === 'win32' }, async (t) => {
  const body = Buffer.from('runtime');
  const server = await serve(t, body);
  // An empty read-only folder: the transfer works, opening the destination for writing does not.
  const dir = path.join(tempDir(t, 'write'), 'read-only');
  const { mkdirSync } = await import('node:fs');
  mkdirSync(dir, 0o500);
  const download = downloadInto(dir, body);
  await assert.rejects(fetchRuntime([server.base], download, () => {}, () => false), /写入运行时下载文件失败：/);
});

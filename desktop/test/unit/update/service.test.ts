import assert from 'node:assert/strict';
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { generateKeyPair, parseSecretKey, signFile } from '../../../scripts/minisign.mjs';
import type { AppPaths, Brand, ShellHost, UpdateDeps } from '../../../src/main/contracts/index.ts';
import { BUSY_RETRIES, BUSY_RETRY_MIN_MS, createService } from '../../../src/main/update/service.ts';
import { resetForTests, status } from '../../../src/main/update/state.ts';
import { serveHttp, tempDir } from '../_helpers.ts';

interface Release { version: string; body: Buffer; signature: string; busy?: boolean }

async function releaseServer(t: test.TestContext, release: Release) {
  const seen: string[] = [];
  const { base } = await serveHttp((req, res) => {
    seen.push(`${req.url} ${req.headers['x-desktop-update-mode'] ?? ''}`.trim());
    if (req.url?.startsWith('/api/v1/desktop/latest.json')) {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ version: release.version, notes: '修复问题', pub_date: null,
        platforms: { 'windows-x86_64': { url: `http://${req.headers.host}/pkg`, signature: release.signature } } }));
    }
    if (release.busy) return res.writeHead(503).end();
    res.writeHead(200, { 'content-length': release.body.length });
    res.end(release.body);
  }, t);
  return { base, seen };
}

function fakeShell(answer: boolean) {
  const log: string[] = [];
  const shell = {
    showInfo: async (title: string, message: string) => { log.push(`info ${title}: ${message}`); },
    showError: async (title: string, message: string) => { log.push(`error ${title}: ${message}`); },
    confirm: async (title: string, message: string, ok: string, cancel: string) => {
      log.push(`confirm ${title}: ${message} [${ok}/${cancel}]`);
      return answer;
    },
    updateProgress: {
      show: () => { log.push('progress show'); },
      set: (state: { phase: string }) => { log.push(`progress ${state.phase}`); },
      close: () => { log.push('progress close'); },
    },
  } as unknown as ShellHost;
  return { shell, log };
}

async function setup(t: test.TestContext, release: (key: { secret: string }) => Promise<Release>, answer = true,
  overrides: { publicKey?: string } = {}) {
  resetForTests();
  const root = tempDir(t, 'update-service-');
  const pair = generateKeyPair();
  const { base, seen } = await releaseServer(t, await release(pair));
  const { shell, log } = fakeShell(answer);
  const installed: string[] = [];
  const deps = {
    brand: { name: 'HugAgentOS', appVersion: '1.0.5' } as Brand,
    paths: { cacheDir: join(root, 'cache') } as AppPaths,
    updateBase: base, target: 'windows-x86_64', bundleKind: 'nsis', shell,
    install: async (pkg: string) => { installed.push(pkg); return new Promise<never>(() => {}); },
  } satisfies UpdateDeps;
  const waits: number[] = [];
  const service = createService(deps, {
    publicKey: overrides.publicKey ?? pair.publicKey, tempDir: root, random: () => 0,
    wait: async (ms, signal) => { waits.push(ms); return !signal.aborted; },
  });
  return { service, log, installed, seen, waits, root, pair };
}

async function signed(t: test.TestContext, pair: { secret: string }, body: Buffer): Promise<Release> {
  const file = join(tempDir(t, 'sign-'), 'pkg');
  writeFileSync(file, body);
  return { version: '1.0.6', body, signature: await signFile(file, parseSecretKey(pair.secret)) };
}

test('a confirmed update downloads, verifies a private copy and installs it', async (t) => {
  const { service, log, installed, root } = await setup(t, (pair) => signed(t, pair, Buffer.from('MZ installer')));
  void service.checkInteractive();
  for (let i = 0; i < 1000 && !installed.length; i++) await new Promise((r) => setTimeout(r, 5));
  assert.match(log[0]!, /^confirm .*发现新版本：1\.0\.6/s);
  assert.equal(log.at(-1), 'progress done', log.join('|'));
  assert.equal(installed.length, 1);
  assert.match(installed[0]!, /HugAgentOS-1\.0\.6-updater-[^/\\]+[/\\]HugAgentOS-1\.0\.6-installer\.exe$/);
  assert.equal(readFileSync(installed[0]!, 'utf8'), 'MZ installer');
  assert.equal(readdirSync(join(root, 'cache', 'updates')).filter((n) => n.endsWith('.pkg')).length, 1);
  assert.equal(status().available_version, '1.0.6');
});

test('a declined update keeps the offer and installs nothing; a click while busy is refused', async (t) => {
  const { service, log, installed } = await setup(t, (pair) => signed(t, pair, Buffer.from('x')), false);
  const first = service.checkInteractive();
  await service.checkInteractive();
  await first;
  assert.ok(log.includes('info HugAgentOS 更新: 当前版本：1.0.5\n正在检查或安装更新，请稍候。'));
  assert.equal(installed.length, 0);
  assert.equal(status().available_version, '1.0.6');
});

test('a tampered package is rejected, removed and reported', async (t) => {
  const { service, log, installed, root } = await setup(t, async (pair) => ({ ...(await signed(t, pair, Buffer.from('good'))), body: Buffer.from('evil') }));
  await service.checkInteractive();
  assert.equal(installed.length, 0);
  assert.match(log.at(-1)!, /^error HugAgentOS 更新: 当前版本：1\.0\.5\n\n安装更新失败：更新包签名校验失败：/);
  assert.ok(log.includes('progress close'));
  assert.equal(readdirSync(join(root, 'cache', 'updates')).length, 0);
});

test('prefetch stages the package in the background without asking', async (t) => {
  const { service, log, seen, root } = await setup(t, (pair) => signed(t, pair, Buffer.from('pkg')));
  await service.prefetch();
  assert.deepEqual(log, []);
  assert.ok(seen.includes('/pkg background'));
  assert.equal(readdirSync(join(root, 'cache', 'updates')).filter((n) => n.endsWith('.pkg')).length, 1);
});

test('prefetch backs off 5–15 minutes on a busy source, at most six retries', async (t) => {
  const { service, waits, seen } = await setup(t, async (pair) => ({ ...(await signed(t, pair, Buffer.from('p'))), busy: true }));
  await service.prefetch();
  assert.equal(waits.length, BUSY_RETRIES + 1);
  assert.equal(waits[0], 0);
  assert.ok(waits.slice(1).every((ms) => ms === BUSY_RETRY_MIN_MS));
  assert.equal(seen.filter((line) => line.startsWith('/pkg')).length, BUSY_RETRIES + 1);
});

test('an unusable updater public key is a missing updater configuration', async (t) => {
  const { service, log, installed } = await setup(t, (pair) => signed(t, pair, Buffer.from('x')), true, { publicKey: '' });
  await service.checkInteractive();
  assert.match(log.at(-1)!, /^error HugAgentOS 更新: 当前版本：1\.0\.5\n\n无法准备更新目录：缺少更新器配置$/);
  assert.equal(installed.length, 0);
});

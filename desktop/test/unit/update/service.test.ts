import assert from 'node:assert/strict';
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { generateKeyPair, parseSecretKey, signFile } from '../../../scripts/minisign.mjs';
import type { AppPaths, Brand, ShellHost, UpdateDeps } from '../../../src/main/contracts/index.ts';
import { BUSY_RETRIES, BUSY_RETRY_MIN_MS, createService } from '../../../src/main/update/service.ts';
import { resetForTests, status } from '../../../src/main/update/state.ts';

interface Release { version: string; body: Buffer; signature: string; busy?: boolean }

async function releaseServer(t: test.TestContext, release: Release | null) {
  const seen: string[] = [];
  const server = createServer((req, res) => {
    seen.push(`${req.url} ${req.headers['x-desktop-update-mode'] ?? ''}`.trim());
    const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    if (req.url?.startsWith('/api/v1/desktop/latest.json')) {
      if (!release) return res.writeHead(204).end();
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ version: release.version, notes: '修复问题', pub_date: null,
        platforms: { 'windows-x86_64': { url: `${origin}/pkg`, signature: release.signature } } }));
    }
    if (release?.busy) return res.writeHead(503).end();
    res.writeHead(200, { 'content-length': release!.body.length });
    res.end(release!.body);
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise<void>((resolve) => { server.closeAllConnections(); server.close(() => resolve()); }));
  return { base: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, seen };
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

async function setup(t: test.TestContext, release: (key: { secret: string }) => Promise<Release | null>, answer = true,
  overrides: { publicKey?: string; show?: () => unknown } = {}) {
  resetForTests();
  const root = mkdtempSync(join(tmpdir(), 'update-service-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const pair = generateKeyPair();
  const { base, seen } = await releaseServer(t, await release(pair));
  const { shell, log } = fakeShell(answer);
  if (overrides.show) (shell.updateProgress as { show: () => unknown }).show = overrides.show;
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

async function signed(pair: { secret: string }, body: Buffer, version = '1.0.6'): Promise<Release> {
  const dir = mkdtempSync(join(tmpdir(), 'sign-'));
  const file = join(dir, 'pkg');
  writeFileSync(file, body);
  const signature = await signFile(file, parseSecretKey(pair.secret));
  rmSync(dir, { recursive: true, force: true });
  return { version, body, signature };
}

test('no update: informs the user and clears the offer', async (t) => {
  const { service, log } = await setup(t, async () => null);
  await service.checkInteractive();
  assert.deepEqual(log, ['info HugAgentOS 更新: 当前版本：1.0.5\n当前平台暂无可用更新。']);
  assert.equal(status().busy, false);
});

test('a confirmed update downloads, verifies a private copy and installs it', async (t) => {
  const { service, log, installed, root } = await setup(t, (pair) => signed(pair, Buffer.from('MZ installer')));
  void service.checkInteractive();
  await new Promise((r) => setTimeout(r, 300));
  assert.equal(log[0], 'confirm HugAgentOS 更新: 当前版本：1.0.5\n发现新版本：1.0.6\n\n修复问题\n\n是否现在下载并更新？更新完成后应用会自动重启。 [立即更新/稍后]');
  assert.deepEqual(log.slice(1, 2), ['progress show']);
  assert.ok(log.includes('progress download') && log.at(-1) === 'progress done', log.join('|'));
  assert.equal(installed.length, 1);
  assert.match(installed[0]!, /HugAgentOS-1\.0\.6-updater-[^/\\]+[/\\]HugAgentOS-1\.0\.6-installer\.exe$/);
  assert.equal(readFileSync(installed[0]!, 'utf8'), 'MZ installer');
  assert.equal(readdirSync(join(root, 'cache', 'updates')).filter((n) => n.endsWith('.pkg')).length, 1);
  assert.equal(status().available_version, '1.0.6');
});

test('a declined update keeps the offer and installs nothing; a click while busy is refused', async (t) => {
  const { service, log, installed } = await setup(t, (pair) => signed(pair, Buffer.from('x')), false);
  const first = service.checkInteractive();
  await service.checkInteractive();
  await first;
  assert.ok(log.includes('info HugAgentOS 更新: 当前版本：1.0.5\n正在检查或安装更新，请稍候。'));
  assert.equal(installed.length, 0);
  assert.equal(status().available_version, '1.0.6');
});

test('a tampered package is rejected, removed and reported', async (t) => {
  const { service, log, installed, root } = await setup(t, async (pair) => ({ ...(await signed(pair, Buffer.from('good'))), body: Buffer.from('evil') }));
  await service.checkInteractive();
  assert.equal(installed.length, 0);
  assert.match(log.at(-1)!, /^error HugAgentOS 更新: 当前版本：1\.0\.5\n\n安装更新失败：更新包签名校验失败：/);
  assert.ok(log.includes('progress close'));
  assert.equal(readdirSync(join(root, 'cache', 'updates')).length, 0);
});

test('prefetch stages the package in the background without asking', async (t) => {
  const { service, log, seen, root } = await setup(t, (pair) => signed(pair, Buffer.from('pkg')));
  await service.prefetch();
  assert.deepEqual(log, []);
  assert.ok(seen.includes('/pkg background'));
  assert.equal(readdirSync(join(root, 'cache', 'updates')).filter((n) => n.endsWith('.pkg')).length, 1);
});

test('prefetch backs off 5–15 minutes on a busy source, at most six retries', async (t) => {
  const { service, waits, seen } = await setup(t, async (pair) => ({ ...(await signed(pair, Buffer.from('p'))), busy: true }));
  await service.prefetch();
  assert.equal(waits.length, BUSY_RETRIES + 1);
  assert.equal(waits[0], 0);
  assert.ok(waits.slice(1).every((ms) => ms === BUSY_RETRY_MIN_MS));
  assert.equal(seen.filter((line) => line.startsWith('/pkg')).length, BUSY_RETRIES + 1);
});

test('a progress window that cannot be created or loaded is reported', async (t) => {
  const failing = await setup(t, (pair) => signed(pair, Buffer.from('x')), true, {
    show: () => { throw new Error('no display'); },
  });
  await failing.service.checkInteractive();
  assert.match(failing.log.at(-1)!, /无法打开更新进度卡片：创建窗口失败：no display$/);
  assert.equal(failing.installed.length, 0);

  const timeout = await setup(t, (pair) => signed(pair, Buffer.from('x')), true, {
    show: () => Promise.reject(new Error('等待更新页面加载失败：timeout')),
  });
  await timeout.service.checkInteractive();
  assert.match(timeout.log.at(-1)!, /无法打开更新进度卡片：等待更新页面加载失败：timeout$/);
});

test('an unusable updater public key is a missing updater configuration', async (t) => {
  const { service, log, installed } = await setup(t, (pair) => signed(pair, Buffer.from('x')), true, { publicKey: '' });
  await service.checkInteractive();
  assert.match(log.at(-1)!, /^error HugAgentOS 更新: 当前版本：1\.0\.5\n\n无法准备更新目录：缺少更新器配置$/);
  assert.equal(installed.length, 0);
});

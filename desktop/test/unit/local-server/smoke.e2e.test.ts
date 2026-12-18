// Local smoke test with a real packaged payload. Skipped unless HG_E2E_LOCAL=1.
//
//   HG_E2E_LOCAL=1 node --test test/unit/local-server/smoke.e2e.test.ts
//
// Resources come from HG_E2E_RESOURCES, else /Applications/HugAgentOS.app/Contents/Resources,
// else desktop/generated. Everything (install root, data, logs) lives in a temporary directory
// that is removed afterwards; free ports are used so a running desktop app is not disturbed.
// HG_E2E_UNPACK_ONLY=1 stops after unpack + validation + runtime smoke test (no server start).
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync } from 'node:fs';
import net, { type AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { managerFromConfig } from '../../../src/main/local-server/index.ts';
import { tailFile } from '../../../src/main/local-server/logging.ts';
import type { PayloadTarget } from '../../../src/main/contracts/index.ts';
import { installPayloads, isWindowsTarget, resolvedActive, runtimeReleaseDir } from '../../../src/main/payload/index.ts';
import { findStaleServerProc, findStaleServerPs, killStalePosix, spawnPosixGroup } from '../../../src/main/process/index.ts';

const enabled = process.env.HG_E2E_LOCAL === '1';
const here = path.dirname(fileURLToPath(import.meta.url));

function resourceDir(): string | null {
  const candidates = [
    process.env.HG_E2E_RESOURCES,
    '/Applications/HugAgentOS.app/Contents/Resources',
    path.resolve(here, '../../../generated'),
  ].filter((value): value is string => Boolean(value));
  return candidates.find((dir) => existsSync(path.join(dir, 'runtime-manifest.json')) && existsSync(path.join(dir, 'server-ce.zip'))) ?? null;
}

async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

/** The `/health` service name the packaged backend reports (`api/health.py`). */
function serviceName(sourceDir: string): string {
  const source = readFileSync(path.join(sourceDir, 'src/backend/api/health.py'), 'utf8');
  return process.env.HG_E2E_SERVICE ?? /service\s*=\s*["']([^"']+)["']/.exec(source)?.[1] ?? 'hugagent';
}

test('packaged payload installs into a temporary root and passes the health check', { skip: !enabled, timeout: 30 * 60_000 }, async (t) => {
  const resources = resourceDir();
  assert.ok(resources, 'no packaged resources found; set HG_E2E_RESOURCES');
  if (process.platform === 'win32') {
    t.skip('the Windows smoke needs the native Job Object module; run it from the Electron build');
    return;
  }
  const target = `${{ darwin: 'darwin', linux: 'linux', win32: 'windows' }[process.platform as string]}-${process.arch === 'arm64' ? 'aarch64' : 'x86_64'}` as PayloadTarget;
  const base = mkdtempSync(path.join(realpathSync(tmpdir()), 'hugagent-smoke-'));
  t.after(() => rmSync(base, { recursive: true, force: true }));
  const root = path.join(base, 'local-server');
  const layout = { root, windows: isWindowsTarget(target) };
  const files = {
    bundleArchive: path.join(resources, 'server-ce.zip'),
    bundleManifest: path.join(resources, 'server-ce-manifest.json'),
    runtimeArchive: path.join(resources, 'runtime-core.tar.gz'),
    runtimeManifest: path.join(resources, 'runtime-manifest.json'),
  };
  t.diagnostic(`resources: ${resources}; target: ${target}; root: ${root}`);

  if (process.env.HG_E2E_UNPACK_ONLY === '1') {
    const started = Date.now();
    const release = await installPayloads(
      { layout, target, sourceArchive: files.bundleArchive, sourceManifest: files.bundleManifest, runtimeArchive: files.runtimeArchive, runtimeManifest: files.runtimeManifest },
      { spawnManaged: spawnPosixGroup, progress: (p, m) => t.diagnostic(`${p}% ${m} (${Math.round((Date.now() - started) / 1000)} s)`) },
    );
    assert.equal(resolvedActive(layout)?.active.runtime_id, release.active.runtime_id);
    assert.ok(existsSync(runtimeReleaseDir(layout, release.active.runtime_id)));
    return;
  }

  const port = await freePort();
  // The service name is only known after unpacking; the probe reads it lazily.
  let expected: string | null = null;
  const { probeHealth } = await import('../../../src/main/local-server/health.ts');
  const manager = managerFromConfig({
    root, dataRoot: path.join(base, 'data'), ...files, target, layout,
    port, serverBase: `http://127.0.0.1:${port}`, serviceName: 'unused',
    scriptRunnerPort: await freePort(), mcpPortOffset: 300,
    spawnManaged: spawnPosixGroup,
    findStaleServer: process.platform === 'darwin' ? findStaleServerPs : findStaleServerProc,
    killStaleServer: killStalePosix,
    probe: () => {
      const active = resolvedActive(layout);
      if (!active) return Promise.reject(new Error('not installed'));
      expected ??= serviceName(active.sourceDir);
      return probeHealth(`http://127.0.0.1:${port}`, expected);
    },
  });
  t.after(() => manager.stop());
  const started = Date.now();
  let lastMessage = '';
  const outcome = new Promise<string>((resolve) => {
    manager.subscribe(() => {
      const status = manager.snapshot();
      if (status.message !== lastMessage) {
        lastMessage = status.message;
        t.diagnostic(`${status.phase} ${status.progress}% ${status.message} (${Math.round((Date.now() - started) / 1000)} s)`);
      }
      if (status.phase === 'ready' || status.phase === 'error') resolve(status.phase);
    });
  });
  assert.equal(manager.needsInstall(), true);
  assert.equal(manager.prepareInBackground(), true);
  const phase = await outcome;
  if (phase !== 'ready') {
    const logs = [...manager.snapshot().logs, ...tailFile(path.join(root, 'logs', 'server.log'), 40)].join('\n');
    assert.fail(`local server did not become ready: ${manager.snapshot().message}\n${logs}`);
  }
  assert.equal(await manager.isReady(), true);
  assert.equal(manager.readyGeneration(), 1);
  assert.equal(manager.needsInstall(), false);
  await manager.stop();
  assert.equal(await manager.isReady().then(() => new Promise((r) => setTimeout(r, 1100))).then(() => manager.isReady()), false);
});

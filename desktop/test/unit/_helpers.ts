// Shared loopback HTTP, ephemeral port, temp directory and Brand fixtures for unit tests.
import { mkdtempSync, rmSync } from 'node:fs';
import http from 'node:http';
import net, { type AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import type { TestContext } from 'node:test';
import type { Brand } from '../../src/main/contracts/index.ts';

export function tempDir(t: TestContext, prefix: string): string {
  const dir = mkdtempSync(path.join(tmpdir(), prefix));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

export async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

export async function serveHttp(handler: http.RequestListener): Promise<{ base: string; port: number; server: http.Server; close: () => Promise<void> }> {
  const server = http.createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  return {
    base: `http://127.0.0.1:${port}`,
    port,
    server,
    close: () => new Promise<void>((resolve) => {
      server.closeAllConnections();
      server.close(() => resolve());
    }),
  };
}

export function testBrand(overrides: Partial<Brand> = {}): Brand {
  return {
    name: 'HugAgentOS',
    productName: 'HugAgentOS',
    tagline: 'HugAgentOS AI 智能助手',
    defaultServerBase: '',
    desktopUpdateBase: '',
    loginLogoUrl: null,
    websiteUrl: '',
    localServerPort: 32101,
    localScriptRunnerPort: 8900,
    localMcpPortOffset: 0,
    themeStorageKey: 'hugagent_theme_mode',
    hybridOnly: false,
    appVersion: '1.0.5',
    appIdentifier: 'com.hugagent.desktop',
    updaterPublicKey: '',
    protocolScheme: 'hugagent',
    dataDirName: '.hugagent',
    credentialPrefix: 'HugAgentOS',
    keychainService: 'HugAgentOS Desktop',
    secretService: 'HugAgentOS',
    packageName: 'hugagent',
    defaultProvisionMode: 'local_only',
    ...overrides,
  };
}

// Shared loopback HTTP, ephemeral port, temp directory, credential store and Brand fixtures for unit tests.
import { mkdtempSync, rmSync } from 'node:fs';
import http from 'node:http';
import net, { type AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import type { Duplex } from 'node:stream';
import type { TestContext } from 'node:test';
import type { Brand, CredentialStore } from '../../src/main/contracts/index.ts';
import { createHttpClient, type HttpClient } from '../../src/main/net/index.ts';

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

/** A throwaway HTTP server on 127.0.0.1:0; with `t` it closes after the test. */
export async function serveHttp(handler: http.RequestListener, t?: TestContext): Promise<{ base: string; server: http.Server; close: () => Promise<void> }> {
  const server = http.createServer(handler);
  // Upgraded sockets leave the server's bookkeeping; track every socket to close it.
  const sockets = new Set<Duplex>();
  server.on('connection', (socket: Duplex) => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  const close = () => new Promise<void>((resolve) => {
    for (const socket of sockets) socket.destroy();
    server.close(() => resolve());
  });
  t?.after(close);
  return { base: `http://127.0.0.1:${port}`, server, close };
}

export function readBody(req: http.IncomingMessage): Promise<string> {
  return new Promise((resolve) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => resolve(body));
  });
}

export function testClient(t: TestContext, options?: Parameters<typeof createHttpClient>[0]): HttpClient {
  const client = createHttpClient(options);
  t.after(() => client.destroy());
  return client;
}

export class MemoryStore implements CredentialStore {
  values = new Map<string, string>();
  fail = false;
  read = (key: string) => this.values.get(key) ?? null;
  write = (key: string, token: string) => {
    if (this.fail) throw new Error('locked');
    this.values.set(key, token);
  };
  delete = (key: string) => void this.values.delete(key);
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

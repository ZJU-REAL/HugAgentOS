// Fake ProxyDeps (ShellHost, LocalServerManager, session) and small HTTP/WebSocket clients.
import { mkdtempSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import type { Duplex } from 'node:stream';
import { fileURLToPath } from 'node:url';
import type {
  Brand,
  BridgeSync,
  LocalServerManager,
  LocalServerStatus,
  OpenFileOptions,
  ProvisionMode,
  ProxyDeps,
  ProxyHandle,
  SessionState,
  ShellHost,
} from '../../../src/main/contracts/index.ts';
import { createHttpClient } from '../../../src/main/net/index.ts';
import { emptyBridgeSync } from '../../../src/main/session/index.ts';
import type { ProxyTuning } from '../../../src/main/proxy/context.ts';
import { startProxyWith } from '../../../src/main/proxy/index.ts';

export const SHARED_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../shared');

export const BRAND: Brand = {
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
};

export class FakeSession implements SessionState {
  value = 0;
  active = true;
  restoring = false;
  current: string | null;
  bridgeUser: string | null = null;
  readonly bridge: BridgeSync = emptyBridgeSync();
  #listeners = new Set<() => void>();
  #epochListeners = new Set<() => void>();
  readonly epoch = {
    current: (): number => this.value,
    bump: (): number => {
      this.value += 1;
      for (const listener of [...this.#epochListeners]) listener();
      this.fire();
      return this.value;
    },
    isActive: (): boolean => this.active,
    subscribe: (listener: () => void): (() => void) => {
      this.#epochListeners.add(listener);
      return () => this.#epochListeners.delete(listener);
    },
  };
  constructor(token: string | null = 'tok') {
    this.current = token;
  }
  snapshot() {
    return { token: this.current, bridgeUser: this.bridgeUser, bridge: { ...this.bridge } };
  }
  token() {
    return this.current;
  }
  hasToken() {
    return this.current !== null;
  }
  isCurrent(expected: number, token: string) {
    return expected === this.value && this.active && this.current === token;
  }
  accept(expected: number, token: string) {
    if (expected !== this.value) return false;
    this.current = token;
    this.fire();
    return true;
  }
  clear(expected: number) {
    if (expected !== this.value) return null;
    const old = this.current;
    this.current = null;
    this.fire();
    return old;
  }
  onChange(listener: () => void) {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }
  fire() {
    for (const listener of [...this.#listeners]) listener();
  }
}

export class FakeLocalServer implements LocalServerManager {
  readonly serverBase: string;
  constructor(serverBase = 'http://127.0.0.1:32101') {
    this.serverBase = serverBase;
  }
  status: LocalServerStatus = {
    phase: 'idle',
    progress: 0,
    message: '',
    logs: ['line 1'],
    installed: false,
    ready: false,
    supported: true,
    server_base: 'http://127.0.0.1:32101',
  };
  installed = false;
  calls: string[] = [];
  #listeners = new Set<() => void>();
  needsInstall() { return !this.installed; }
  installInBackground() { this.calls.push('install'); }
  startInBackground() { this.calls.push('start'); }
  prepareInBackground() {
    if (this.needsInstall()) this.installInBackground();
    else this.startInBackground();
    return true;
  }
  async stop() {}
  async isReady() { return this.status.ready; }
  reportedReady() { return this.status.ready; }
  snapshot() { return structuredClone(this.status); }
  readyGeneration() { return 0; }
  subscribe(listener: () => void) {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }
  setBridgeSecret() {}
  setBrowserHost() {}
  setRuntimeSources() {}
  notifyChanged() {
    for (const listener of [...this.#listeners]) listener();
  }
  change(patch: Partial<LocalServerStatus>) {
    this.status = { ...this.status, ...patch };
    this.notifyChanged();
  }
}

export class FakeShell implements ShellHost {
  actions: string[] = [];
  confirmAnswer = true;
  confirms: string[][] = [];
  openResult: string[] | null = null;
  saveResult: string | null = null;
  dialogs: OpenFileOptions[] = [];
  opened: string[] = [];
  /** Resolves pending dialogs; set to a promise to hold a dialog open. */
  gate: Promise<void> = Promise.resolve();
  dispatchAction(id: string) { this.actions.push(id); }
  navigateMain() {}
  async showInfo() {}
  async showError() {}
  async confirm(title: string, message: string, ok: string, cancel: string) {
    this.confirms.push([title, message, ok, cancel]);
    await this.gate;
    return this.confirmAnswer;
  }
  async openFileDialog(opts: OpenFileOptions) {
    this.dialogs.push(opts);
    await this.gate;
    return this.openResult;
  }
  async saveFileDialog(opts: OpenFileOptions) {
    this.dialogs.push(opts);
    await this.gate;
    return this.saveResult;
  }
  async openPath() {}
  updateProgress = { show() {}, set() {}, close() {} };
  async openExternal(url: string) { this.opened.push(url); }
  showMain() {}
}

export interface Harness {
  proxy: ProxyHandle;
  base: string;
  origin: string;
  session: FakeSession;
  localServer: FakeLocalServer;
  shell: FakeShell;
  bridge: BridgeSync;
  webDir: string;
  deps: ProxyDeps;
}

export const INDEX_HTML = '<!doctype html><html><head></head><body><div id="root"></div></body></html>';

export interface HarnessOptions extends Partial<ProxyDeps> {
  /** Cloud base. */
  upstream?: string;
  /** Local server base. */
  localBase?: string;
  provisionMode?: ProvisionMode;
}

export async function startHarness(options: HarnessOptions = {}, tuning: Partial<ProxyTuning> = {}): Promise<Harness> {
  const { upstream, localBase = 'http://127.0.0.1:9', provisionMode = 'cloud_only', ...overrides } = options;
  const webDir = mkdtempSync(path.join(tmpdir(), 'proxy-web-'));
  writeFileSync(path.join(webDir, 'index.html'), INDEX_HTML);
  const session = new FakeSession();
  const localServer = new FakeLocalServer(localBase);
  const shell = new FakeShell();
  const serverBase = upstream ?? 'http://127.0.0.1:9';
  const client = createHttpClient();
  const deps: ProxyDeps = {
    brand: BRAND,
    provisioned: true,
    paths: {
      configDir: webDir, localDataDir: webDir, cacheDir: webDir, localServerRoot: webDir, localServerDataDir: webDir,
      capsRoot: webDir, resourceDir: webDir, webDir, sharedDir: SHARED_DIR, homeDir: webDir, electronUserData: webDir,
    },
    config: {
      raw: { deployment_mode: 'remote', provision_mode: provisionMode, cloud_server_base: serverBase, server_base: serverBase, cookie_name: 'jx_session', insecure_tls: false },
      serverBaseTrimmed: () => serverBase.replace(/\/+$/, ''),
      usesLocalServer: () => false,
      provisionMode: () => provisionMode,
      cloudBase: () => serverBase,
      updateBase: () => serverBase,
    },
    session,
    localServer,
    shell,
    http: client,
    initModePrefill: 'cloud_only',
    platformName: 'macos',
    chromeVariant: 'mac',
    logout: async () => {},
    loginView: () => ({ status: '', message: '', confirm_code: '' }),
    updateStatus: () => ({ current_version: BRAND.appVersion, available_version: null, busy: false }),
    bridgeSecret: 'secret',
    ...overrides,
  };
  const started = await startProxyWith(deps, tuning);
  const proxy: ProxyHandle = {
    ...started,
    close: async () => {
      await started.close();
      client.destroy();
    },
  };
  return { proxy, base: proxy.origin, origin: proxy.origin, session, localServer, shell, bridge: session.bridge, webDir, deps };
}

/** A throwaway HTTP server on 127.0.0.1:0. */
export async function listen(handler: http.RequestListener): Promise<{ server: http.Server; base: string; close: () => Promise<void> }> {
  const server = http.createServer(handler);
  // Upgraded sockets leave the server's bookkeeping; track every socket to close it.
  const sockets = new Set<Duplex>();
  server.on('connection', (socket: Duplex) => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  return {
    server,
    base: `http://127.0.0.1:${port}`,
    close: () => new Promise<void>((resolve) => {
      for (const socket of sockets) socket.destroy();
      server.closeAllConnections();
      server.close(() => resolve());
    }),
  };
}

export interface RawResponse {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: Buffer;
}

/** HTTP request that never decodes, so it sees exactly the bytes on the wire. */
export function request(url: string, options: { method?: string; headers?: Record<string, string>; body?: string | Buffer } = {}): Promise<RawResponse> {
  return new Promise((resolve, reject) => {
    const req = http.request(url, { method: options.method ?? 'GET', headers: options.headers ?? {}, agent: false }, (res) => {
      const chunks: Buffer[] = [];
      res.on('data', (chunk: Buffer) => chunks.push(chunk));
      res.on('end', () => resolve({ status: res.statusCode ?? 0, headers: res.headers, body: Buffer.concat(chunks) }));
      res.on('error', reject);
    });
    req.on('error', reject);
    req.end(options.body);
  });
}

/** Masked client frame. */
export function clientFrame(opcode: number, payload: Buffer, fin = true): Buffer {
  const mask = Buffer.from([1, 2, 3, 4]);
  const length = payload.length;
  let header: Buffer;
  if (length < 126) header = Buffer.from([(fin ? 0x80 : 0) | opcode, 0x80 | length]);
  else if (length < 0x10000) {
    header = Buffer.alloc(4);
    header[0] = (fin ? 0x80 : 0) | opcode;
    header[1] = 0x80 | 126;
    header.writeUInt16BE(length, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = (fin ? 0x80 : 0) | opcode;
    header[1] = 0x80 | 127;
    header.writeBigUInt64BE(BigInt(length), 2);
  }
  const masked = Buffer.from(payload);
  for (let i = 0; i < masked.length; i++) masked[i]! ^= mask[i % 4]!;
  return Buffer.concat([header, mask, masked]);
}

export interface WsClient {
  status: number;
  socket: Duplex | null;
  /** Unmasked frames received so far (opcode, payload). */
  frames: { opcode: number; payload: Buffer }[];
  closed: Promise<void>;
  next(predicate?: (frame: { opcode: number; payload: Buffer }) => boolean): Promise<{ opcode: number; payload: Buffer }>;
}

/** `abandonMs` drops the connection that long after the request if it was not answered. */
export function connectWs(url: string, headers: Record<string, string> = {}, abandonMs?: number): Promise<WsClient> {
  return new Promise((resolve, reject) => {
    const req = http.request(url, {
      agent: false,
      headers: { connection: 'Upgrade', upgrade: 'websocket', 'sec-websocket-version': '13', 'sec-websocket-key': 'dGhlIHNhbXBsZSBub25jZQ==', ...headers },
    });
    req.on('response', (res) => {
      res.resume();
      resolve({ status: res.statusCode ?? 0, socket: null, frames: [], closed: Promise.resolve(), next: () => Promise.reject(new Error('not upgraded')) });
    });
    req.on('upgrade', (res, socket, head) => {
      const frames: { opcode: number; payload: Buffer }[] = [];
      const waiters: (() => void)[] = [];
      let buffer = head;
      const parse = (): void => {
        for (;;) {
          if (buffer.length < 2) return;
          let length = buffer[1]! & 0x7f;
          let offset = 2;
          if (length === 126) { if (buffer.length < 4) return; length = buffer.readUInt16BE(2); offset = 4; }
          else if (length === 127) { if (buffer.length < 10) return; length = Number(buffer.readBigUInt64BE(2)); offset = 10; }
          if (buffer.length < offset + length) return;
          frames.push({ opcode: buffer[0]! & 0x0f, payload: buffer.subarray(offset, offset + length) });
          buffer = buffer.subarray(offset + length);
          for (const wake of waiters.splice(0)) wake();
        }
      };
      socket.on('data', (chunk: Buffer) => { buffer = Buffer.concat([buffer, chunk]); parse(); });
      const closed = new Promise<void>((done) => socket.once('close', () => { for (const wake of waiters.splice(0)) wake(); done(); }));
      socket.on('error', () => {});
      parse();
      let seen = 0;
      resolve({
        status: res.statusCode ?? 101,
        socket,
        frames,
        closed,
        next(predicate = () => true) {
          return new Promise((done, fail) => {
            const look = (): void => {
              while (seen < frames.length) {
                const frame = frames[seen++]!;
                if (predicate(frame)) return done(frame);
              }
              if (socket.destroyed) return fail(new Error('socket closed'));
              waiters.push(look);
            };
            look();
          });
        },
      });
    });
    req.on('error', reject);
    req.end();
    if (abandonMs !== undefined) setTimeout(() => req.destroy(new Error('abandoned')), abandonMs);
  });
}

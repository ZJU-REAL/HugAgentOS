// Runtime view of ProxyDeps shared by the proxy routes.
import type http from 'node:http';
import type { ProvisionMode, ProxyDeps } from '../contracts/index.ts';

// The TCP + TLS connect budget (10 s) belongs to the shared HttpClient's agents.
export interface ProxyTuning {
  /** Response-header budget after the upload finished. */
  headerBudgetMs: number;
  /** Upstream WebSocket handshake. */
  websocketConnectMs: number;
  /** Ping interval on /__desktop/events/socket. */
  pingMs: number;
  /** Workbench grant sweep. */
  sweepMs: number;
}

export const DEFAULT_TUNING: ProxyTuning = {
  headerBudgetMs: 120_000,
  websocketConnectMs: 15_000,
  pingMs: 15_000,
  sweepMs: 60_000,
};

export const TARGET_HEADER = 'x-hugagent-target';
export const BRIDGE_SECRET_HEADER = 'x-desktop-bridge';
export const BRIDGE_USER_HEADER = 'x-desktop-bridge-user';
/** The workbench platform's bootstrap key, sent by the SPA; never forwarded upstream. */
export const WORKBENCH_KEY_HEADER = 'x-workbench-native';

export class ProxyContext {
  readonly deps: ProxyDeps;
  readonly tuning: ProxyTuning;
  readonly serverBase: string;
  readonly localBase: string;
  readonly provisionMode: ProvisionMode;
  /** The session talks to the local server itself (LocalOnly). */
  readonly activeLocal: boolean;
  /** Dual mode: marked requests go to the local execution plane. */
  readonly hybridLocal: boolean;
  readonly bridgeSecret: string;
  /** Bound port, set once the listener is up. */
  port = 0;

  constructor(deps: ProxyDeps, tuning: ProxyTuning) {
    this.deps = deps;
    this.tuning = tuning;
    this.serverBase = deps.config.serverBaseTrimmed();
    this.localBase = deps.localServer.serverBase;
    this.provisionMode = deps.config.provisionMode();
    this.activeLocal = deps.config.usesLocalServer();
    this.hybridLocal = this.provisionMode === 'dual';
    this.bridgeSecret = deps.bridgeSecret;
  }

  /** Read per request: a login replaces it with the server's name. */
  get cookieName(): string {
    return this.deps.config.raw.cookie_name;
  }

  /** SessionEpoch: `matches(expected) && isActive()`. */
  sessionCurrent(expected: number): boolean {
    const { epoch } = this.deps.session;
    return epoch.current() === expected && epoch.isActive();
  }

  /** Keep-alive agent of the shared HttpClient; it times out fresh connects. */
  agentFor(url: URL): http.Agent {
    return this.deps.http.agentFor(url);
  }

  /** Watch account changes: fires on every session change and every epoch bump/activate. */
  watchSession(onChange: () => void): () => void {
    const offSession = this.deps.session.onChange(onChange);
    const offEpoch = this.deps.session.epoch.subscribe(onChange);
    return () => {
      offSession();
      offEpoch();
    };
  }
}

export function sendText(res: http.ServerResponse, status: number, body: string): void {
  const payload = Buffer.from(body);
  res.writeHead(status, { 'content-type': 'text/plain; charset=utf-8', 'content-length': payload.length });
  res.end(payload);
}

export function sendJson(res: http.ServerResponse, status: number, value: unknown, extra: Record<string, string> = {}): void {
  const payload = Buffer.from(JSON.stringify(value));
  res.writeHead(status, { 'content-type': 'application/json', 'content-length': payload.length, ...extra });
  res.end(payload);
}

export function sendStatus(res: http.ServerResponse, status: number): void {
  res.writeHead(status, { 'content-length': 0 });
  res.end();
}

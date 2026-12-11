// Contract: local reverse proxy incl. shell pages, SPA, events, websocket and the
// workbench platform router.

import type { Brand, ConfigView, ProvisionMode, AppPaths } from './config.ts';
import type { BridgeSync, DeviceLoginView, SessionState } from './session.ts';
import type { LocalServerManager } from './local-server.ts';
import type { ShellHost } from './shell.ts';
import type { UpdateStatus } from './update.ts';
import type { HttpClient } from '../net/index.ts';

export interface ProxyDeps {
  brand: Brand;
  paths: AppPaths;
  config: ConfigView;
  session: SessionState;
  localServer: LocalServerManager;
  shell: ShellHost;
  /** Shared HTTP client: its keep-alive agents (10 s connect timeout, insecure_tls) carry the forwarded requests. */
  http: HttpClient;
  /** Startup state the proxy routes read. */
  activeLocal: boolean;
  provisionMode: ProvisionMode;
  initModePrefill: ProvisionMode;
  cloudServerBase: string;
  localBase: string;
  hybridLocal: boolean;
  /** Value of `__HG_PLATFORM__`/`data-desktop-platform`: 'macos' | 'windows' | 'linux'. */
  platformName: 'macos' | 'windows' | 'linux';
  /** Chrome variant injected into the SPA and shell pages. */
  chromeVariant: 'mac' | 'windows';
  /** Host-initiated logout, for the workbench `logout` op. */
  logout: () => Promise<void>;
  /** SessionEpoch.isActive. */
  sessionActive: () => boolean;
  /** BridgeSync of the current account, serialized as-is in status frames. */
  bridgeSync: () => BridgeSync;
  /** Device-login view served by /__desktop/login/status. */
  loginView: () => DeviceLoginView;
  /** Initial UpdateStatus; later changes arrive through `ProxyHandle.emit('update', status)`. */
  updateStatus: () => UpdateStatus;
  /** bridge.secret (loaded at startup in every mode). */
  bridgeSecret: string;
}

export interface ProxyHandle {
  readonly port: number;
  readonly origin: string; // http://127.0.0.1:<port>
  close(): Promise<void>;
  /**
   * Push a desktop event (SSE + /__desktop/events/socket) with the flat frame shape.
   * `emit('update', UpdateStatus)` replaces the update field; any other event (e.g. 'bridge'
   * after a BridgeSync change) re-reads the full status. Subscribers get a frame only if it
   * differs from the previous one.
   */
  emit(event: string, payload: unknown): void;
  /** Workbench native key embedded in `__HG_PLATFORM__.key`. */
  readonly workbenchKey?: string;
}

export type StartProxy = (deps: ProxyDeps) => Promise<ProxyHandle>;

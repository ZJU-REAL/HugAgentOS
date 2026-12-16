// Contract: local reverse proxy incl. shell pages, SPA, events, websocket and the
// workbench platform router.

import type { AppPaths, Brand, ConfigView, ProvisionMode } from './config.ts';
import type { DeviceLoginView, SessionState } from './session.ts';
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
  /** A run mode is chosen (server.json complete): the menus offer what it allows. */
  provisioned: boolean;
  /** Mode preselected on the init page. */
  initModePrefill: ProvisionMode;
  /** Value of `__HG_PLATFORM__`/`data-desktop-platform`: 'macos' | 'windows' | 'linux'. */
  platformName: 'macos' | 'windows' | 'linux';
  /** Chrome variant injected into the SPA and shell pages. */
  chromeVariant: 'mac' | 'windows';
  /** Host-initiated logout, for the workbench `logout` op. */
  logout: () => Promise<void>;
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
   * Push a desktop event (/__desktop/events/socket) with the flat frame shape.
   * `emit('update', UpdateStatus)` replaces the update field; any other event (e.g. 'bridge'
   * after a BridgeSync change) re-reads the full status. Subscribers get a frame only if it
   * differs from the previous one.
   */
  emit(event: string, payload: unknown): void;
  /** Workbench native key embedded in `__HG_PLATFORM__.key`. */
  readonly workbenchKey: string;
}

export type StartProxy = (deps: ProxyDeps) => Promise<ProxyHandle>;

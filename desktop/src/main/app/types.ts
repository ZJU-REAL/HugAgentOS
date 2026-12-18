// Shared shape of the running shell. Type-only module: ui-shell modules receive a Shell and
// never reach for globals, so test/electron can boot the shell with fake service modules.
import type { BrowserWindow } from 'electron';
import type {
  AppPaths, Brand, ConfigStore, ConfigView, LocalServerManager, Prefs, SessionState, ShellHost, UpdateService,
} from '../contracts/index.ts';
import type { ShellPlatform } from '../platform/index.ts';
import type { SessionFlows } from '../session/index.ts';

export interface ShellRuntime {
  brand: Brand;
  paths: AppPaths;
  platform: ShellPlatform;
  configStore: ConfigStore;
  prefs: Prefs;
  /**
   * Config as resolved at startup, the one source every UI module reads (server_base etc. do not
   * change while the app runs; a run-mode change relaunches, except the hybrid-only first run, whose
   * fixed dual config is already this snapshot).
   */
  config: ConfigView;
  /** Whether the run mode is chosen; the hybrid-only first run sets it without a relaunch. */
  provisioned: boolean;
  session: SessionState;
  localServer: LocalServerManager;
  flows: SessionFlows | null;
  update: UpdateService | null;
  hybridLocal: boolean;
  /** Proxy port; 0 until the proxy is listening. */
  port: number;
  /** Icon directories for the tray, most specific first. */
  iconDirs: string[];
}

export interface WindowRegistry {
  get(label: string): BrowserWindow | null;
  all(): { label: string; win: BrowserWindow }[];
  activeDesktopLabel(): string;
  build(label: string, url: string): BrowserWindow;
  newDesktopWindow(): void;
  showMain(): void;
  toggleQuickAsk(): void;
  navigateSessionWindows(url: string): void;
  openCloseConfirm(targetLabel: string): void;
}

export interface ZoomController {
  current(): number;
  adjust(delta: number): void;
  attach(win: BrowserWindow): void;
}

export interface Shell {
  readonly rt: ShellRuntime;
  readonly windows: WindowRegistry;
  readonly zoom: ZoomController;
  readonly host: ShellHost;
  /** Dispatch a menu action, optionally for one window. */
  dispatch(id: string, label?: string): void;
  /** Stop the local server, then exit (optionally relaunching). Idempotent. */
  exit(opts?: { relaunch?: boolean }): void;
  /** True once exit() started: window close handlers stop intercepting. */
  isQuitting(): boolean;
  url(path: string): string;
  homeUrl(): string;
  /** Message box with brand title and a single OK. */
  info(message: string, title?: string): Promise<void>;
  /** Native folder picker. */
  pickFolder(parent: BrowserWindow | null): Promise<string | null>;
  log(scope: string, message: string, error?: unknown): void;
}

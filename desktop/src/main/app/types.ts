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
  /** Config as resolved at startup (server_base etc. do not change while the app runs). */
  config: ConfigView;
  session: SessionState;
  localServer: LocalServerManager;
  flows: SessionFlows | null;
  update: UpdateService | null;
  hybridLocal: boolean;
  /** Proxy port; 0 until the proxy is listening. */
  port: number;
  /** Absolute path of dist/preload/index.cjs. */
  preloadPath: string;
  /** Icon directories for the tray, most specific first. */
  iconDirs: string[];
}

export interface WindowRegistry {
  get(label: string): BrowserWindow | null;
  labelOf(win: BrowserWindow): string | null;
  all(): { label: string; win: BrowserWindow }[];
  activeDesktopLabel(): string;
  build(label: string, url: string): BrowserWindow;
  newDesktopWindow(): void;
  showMain(): void;
  toggleQuickAsk(): void;
  openServerConfigIn(label: string): void;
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
  loginIdleUrl(): string;
  waitingUrl(): string;
  /** Message box with brand title and a single OK. */
  info(message: string, title?: string): Promise<void>;
  /** Native folder picker. */
  pickFolder(parent: BrowserWindow | null): Promise<string | null>;
  log(scope: string, message: string, error?: unknown): void;
}

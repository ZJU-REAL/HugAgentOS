// ShellPlatform: PlatformAdapter (contracts/platform.ts) plus the shell-only knobs ui-shell
// modules need. Everything OS-specific the shell does is answered here.
import type { App, BrowserWindow, NativeImage, Rectangle } from 'electron';
import type { AppPaths, PlatformAdapter } from '../contracts/index.ts';

export interface ShellPlatform extends PlatformAdapter {
  /** 'darwin' | 'win32' | 'linux', for logs only. */
  readonly os: string;
  readonly arch: string;
  /** UpdateDeps.bundleKind: how installUpdate applies a package on this build. */
  readonly bundleKind: 'nsis' | 'app' | 'appimage' | 'deb';
  /** Called before app 'ready' (e.g. command-line switches). */
  configureBeforeReady(app: App): void;
  /** Main window position (Windows/Linux: OS-default-like cascade, not centred). null = let the OS/Electron place it. */
  mainWindowPosition(index: number, workArea: Rectangle, size: { width: number; height: number }): { x: number; y: number } | null;
  /** Tray context menu: 'native' = setContextMenu (Windows/Linux), 'popup' = only on right click (macOS). */
  readonly trayMenuMode: 'native' | 'popup';
  trayIcon(iconDirs: string[]): NativeImage;
  /** Register hugagent:// at runtime (dev builds on Windows/Linux). */
  readonly registersProtocolAtRuntime: boolean;
  /** macOS keeps running with no visible window and restores it on Dock activate. */
  readonly restoresOnActivate: boolean;
  /** Inputs to config.resolvePaths. */
  pathInputs(app: App): { localAppData: string | null; cache: string };
  /** The native module / config dir become known during bootstrap. */
  attach(deps: PlatformAttach): void;
  /** Build targets that keep an older on-disk layout rewrite the resolved paths here. */
  adjustPaths?(paths: AppPaths): AppPaths;
  /** Move a credential kept by an older client into credentialStore; returns an outcome for the log. */
  migrateLegacyCredentials?(input: { configDir: string; serverBase: string }): string;
  /** Download helpers need the active window list for the Windows flyout. */
  onWindowCreated?(win: BrowserWindow): void;
}

export interface PlatformAttach {
  resourceDir: string;
  appRoot: string;
  configDir: string;
  sharedDir: string;
}

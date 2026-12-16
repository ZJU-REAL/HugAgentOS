// Everything OS-specific the shell does, answered by one adapter per OS. Only platform/ branches
// on the OS (lint-enforced).
import type { App, BrowserWindow, BrowserWindowConstructorOptions, DownloadItem, NativeImage, Rectangle, RelaunchOptions } from 'electron';
import type { Shell } from '../app/types.ts';
import type { AppPaths, BundleKind, CredentialStore, LocalServerPlatform, PayloadTarget } from '../contracts/index.ts';

export interface Size {
  width: number;
  height: number;
}

export type CloseDecision = 'hide' | 'exit' | 'ask';

export interface ShellPlatform extends LocalServerPlatform {
  readonly target: Exclude<PayloadTarget, 'unsupported'>;
  readonly name: 'macos' | 'windows' | 'linux';
  readonly chromeVariant: 'mac' | 'windows';
  /** Package format installUpdate applies on this build. */
  readonly bundleKind: BundleKind;
  /** Session credentials, stored under the brand's service names. */
  credentialStore(inputs: CredentialStoreInputs): CredentialStore;
  /** Register the brand's URL scheme at runtime (dev builds on Windows/Linux). */
  readonly registersProtocolAtRuntime: boolean;
  /** macOS keeps running with no visible window and restores it on Dock activate. */
  readonly restoresOnActivate: boolean;
  /** Tray context menu: 'native' = setContextMenu (Windows/Linux), 'popup' = only on right click (macOS). */
  readonly trayMenuMode: 'native' | 'popup';

  /** Called before app 'ready' (e.g. command-line switches). */
  configureBeforeReady?(app: App): void;
  /** Inputs to config.resolvePaths. */
  pathInputs(app: App): { localAppData: string | null; cache: string };
  /** Build targets with their own directory layout (UOS) rewrite the resolved paths here. */
  adjustPaths?(paths: AppPaths): AppPaths;
  /** The resource and config directories, known once bootstrap starts. */
  attach?(deps: PlatformAttach): void;
  /** Offscreen browser pages render with GPU frames (browser-host backend). */
  readonly offscreenFramesOnGpu: boolean;
  /**
   * Skill scripts render through the shell's relay socket: macOS and Linux runtimes ship
   * scripts/render-relay.py instead of Chromium's headless shell.
   */
  readonly relaysSkillRendering: boolean;

  mainWindowOptions(size: Size): BrowserWindowConstructorOptions;
  /** Main window position (Windows/Linux: OS-default-like cascade, not centred). null = let the OS place it. */
  mainWindowPosition(index: number, workArea: Rectangle, size: Size): { x: number; y: number } | null;
  /** macOS application menu; the other systems use the in-window title bar. */
  installAppMenu?(shell: Shell): void;
  onCloseRequested(closeActionPref: 'minimize' | 'exit' | null): CloseDecision;
  handleDownload(item: DownloadItem, win: BrowserWindow | null): void;
  trayIcon(iconDirs: string[]): NativeImage;
  /**
   * Put the verified package in place. Resolves when the app must exit: 'relaunch' for a replaced
   * build, 'exit' when a started installer relaunches it.
   */
  installUpdate(pkgPath: string): Promise<'relaunch' | 'exit'>;
  /** How app.relaunch() finds this build; omitted where the running executable is the right one. */
  relaunchOptions?(): RelaunchOptions | undefined;
}

export interface PlatformAttach {
  resourceDir: string;
  appRoot: string;
  configDir: string;
  sharedDir: string;
}

export interface CredentialStoreInputs {
  configDir: string;
  /** Brand.keychainService: the macOS Keychain service of the session entries. */
  keychainService: string;
  /** Brand.secretService: the Linux secret-tool service of the session entries. */
  secretService: string;
}

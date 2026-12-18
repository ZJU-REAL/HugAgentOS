// Contract: platform adapter, the only place allowed to branch on OS (lint-enforced).
// Owner: platform/, except `credentialStore`/`spawnManaged`/`findStaleServer`/
// `killStaleServer` which wrap the native module + process/ helpers.

import type { BrowserWindow, BrowserWindowConstructorOptions, DownloadItem } from 'electron';
import type { CredentialStore } from './session.ts';
import type { ManagedChild, PayloadTarget, SpawnOptions } from './local-server.ts';

export interface Size {
  width: number;
  height: number;
}

export type CloseDecision = 'hide' | 'minimize-to-tray' | 'exit' | 'ask';

export interface PlatformAdapter {
  readonly target: Exclude<PayloadTarget, 'unsupported'>;
  readonly name: 'macos' | 'windows' | 'linux';
  readonly chromeVariant: 'mac' | 'windows';
  mainWindowOptions(size: Size): BrowserWindowConstructorOptions;
  installAppMenu(ctx: unknown): void;
  onCloseRequested(win: BrowserWindow, closeActionPref: 'minimize' | 'exit' | null): CloseDecision;
  handleDownload(item: DownloadItem, win: BrowserWindow): void;
  readonly credentialStore: CredentialStore;
  spawnManaged(cmd: string, args: string[], opts: SpawnOptions): ManagedChild;
  /** A local server left by an earlier desktop process: macOS `ps`, Linux `/proc`, Windows
   *  native scan of processes whose image is under `root` (process/stale.ts). */
  findStaleServer(root: string, port: number): Promise<number[]>;
  /** Stop a stale server found above with its whole tree: POSIX process group
   *  TERM → 2 s → KILL, Windows `taskkill /T /F` (process/ killStale*). */
  killStaleServer(pid: number): Promise<void>;
  installUpdate(pkgPath: string): Promise<never>;
  readonly quickAskAccelerator: 'Control+Shift+Space';
}

// Contract: auto update.

import type { Brand, AppPaths } from './config.ts';
import type { ShellHost } from './shell.ts';
import type { PayloadTarget } from './local-server.ts';

/** Update package format. */
export type BundleKind = 'nsis' | 'app' | 'appimage' | 'deb';

export interface UpdateDeps {
  brand: Brand;
  paths: AppPaths;
  updateBase: string;
  target: PayloadTarget;
  shell: ShellHost;
  /** Platform installer (platform adapter → update/install/*). Never returns on success. */
  install(pkgPath: string): Promise<never>;
  /** Package format of this build (names the verified copy handed to `install`). */
  bundleKind: BundleKind;
}

/** Update status JSON, the `update` field of the desktop status frames. */
export interface UpdateStatus {
  current_version: string;
  available_version: string | null;
  busy: boolean;
}

export interface UpdateService {
  /** Background polling + pre-download. */
  start(): void;
  /** Menu/tray "检查更新…" (interactive: shows dialogs). */
  checkInteractive(): Promise<void>;
  stop(): void;
}

export type CreateUpdateService = (deps: UpdateDeps) => UpdateService;

// Contract: auto update.
// Reads the unchanged latest.json manifest and verifies minisign signatures.

import type { Brand, AppPaths } from './config.ts';
import type { ShellHost } from './shell.ts';
import type { PayloadTarget } from './local-server.ts';

export interface UpdateDeps {
  brand: Brand;
  paths: AppPaths;
  updateBase: string;
  target: PayloadTarget;
  shell: ShellHost;
  /** Platform installer (platform adapter → update/install/*). Never returns on success. */
  install(pkgPath: string): Promise<never>;
  /**
   * Updater bundle kind of this build: selects `<target>-<kind>` manifest
   * entries before `<target>`.
   */
  bundleKind: 'nsis' | 'app' | 'appimage' | 'deb';
}

/** Update status JSON, unchanged from 1.0.x (served at /__desktop/update/status). */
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
  /** Current status — also exported as `updateStatus` from update/index.ts. */
  status(): UpdateStatus;
  /** Subscribe to status changes; returns an unsubscribe function. */
  subscribe(listener: (status: UpdateStatus) => void): () => void;
}

export type CreateUpdateService = (deps: UpdateDeps) => UpdateService;

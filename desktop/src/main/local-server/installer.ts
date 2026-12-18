// Install or upgrade the offline local server from the packaged CE tree and runtime, with
// data backup and rollback.
import { mkdir, rm, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';
import {
  installPayloads, needsInstall, pendingRuntimeDownload, pruneOldReleases, restorePrevious, type VerifiedArchive,
} from '../payload/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { errorText } from '../util/errors.ts';
import { backupLocalData, pruneDataBackups, restoreLocalData } from './backup.ts';
import { fetchRuntime } from './runtime-download.ts';
import type { ManagerState } from './state.ts';
import { startInBackground, startServer, stopServer } from './supervisor.ts';

export function installInBackground(state: ManagerState): boolean {
  if (state.shuttingDown || state.installRunning) return false;
  state.installRunning = true;
  void runInstall(state)
    .catch((error) => {
      state.appendLog(`${S.installFailedPrefix}${errorText(error)}`);
      state.update('error', 0, errorText(error));
    })
    .finally(() => {
      state.installRunning = false;
    });
  return true;
}

/** "一键安装并启动": the same version installed only starts, otherwise install/upgrade. */
export function prepareInBackground(state: ManagerState): boolean {
  if (state.shuttingDown) return false;
  if (needsInstall(state.payloadPaths())) return installInBackground(state);
  startInBackground(state);
  return true;
}

/** Slim update packages carry an empty runtime placeholder: download this fingerprint. */
async function acquireRuntime(state: ManagerState): Promise<VerifiedArchive | null> {
  const download = pendingRuntimeDownload(state.payloadPaths());
  if (!download) return null;
  state.appendLog(S.downloadStarting(download.name, (download.archiveSize / 1_048_576).toFixed(0)));
  let lastPercent = -1;
  const verified = await fetchRuntime(
    state.runtimeSources ?? [],
    download,
    (received, total) => {
      const percent = Math.min(100, Math.floor((received * 100) / Math.max(total, 1)));
      if (percent === lastPercent) return;
      lastPercent = percent;
      state.update('installing', 1, S.downloadProgress(percent, (received / 1_048_576).toFixed(0), (total / 1_048_576).toFixed(0)));
    },
    () => state.shuttingDown,
  );
  state.appendLog(S.downloadVerified);
  return verified;
}

function isFile(file: string): Promise<boolean> {
  return stat(file).then((info) => info.isFile(), () => false);
}

/** The upgrade failed before the switch: the installed version goes back to work. */
async function restartOldService(state: ManagerState): Promise<void> {
  state.appendLog(S.restoringOldService);
  await startServer(state).catch((error) => state.appendLog(`${S.restoreOldFailed}${errorText(error)}`));
}

export async function runInstall(state: ManagerState): Promise<void> {
  const c = state.config;
  if (state.shuttingDown) throw new Error(S.shuttingDownNoInstall);
  if (c.target === 'unsupported') throw new Error(S.noOfflineRuntimeForCpu);
  const { sourceArchive, sourceManifest, runtimeArchive, runtimeManifest } = c.resources;
  const present = await Promise.all([sourceArchive, sourceManifest, runtimeArchive, runtimeManifest].map(isFile));
  if (!present.every(Boolean)) {
    throw new Error(S.bundleMissingResources);
  }
  // Download before stopping: the running version keeps serving meanwhile.
  const downloaded = await acquireRuntime(state);
  const upgrading = state.isInstalled();
  await stopServer(state);
  let dataBackup: string | null = null;
  if (upgrading) {
    state.update('installing', 3, S.backingUpData);
    try {
      dataBackup = await backupLocalData(c.dataRoot, path.join(c.root, 'backups'));
    } catch (error) {
      await restartOldService(state);
      throw error;
    }
  }
  // Lines already queued on the log handle must land before the truncation, not after it.
  await state.closeLog();
  try {
    await mkdir(path.dirname(state.installerLogPath()), { recursive: true });
  } catch (error) {
    throw new Error(`${S.createInstallLogDirFailed}${errorText(error)}`);
  }
  try {
    await writeFile(state.installerLogPath(), '');
  } catch (error) {
    throw new Error(`${S.resetInstallLogFailed}${errorText(error)}`);
  }
  state.status.logs = [];
  state.update('installing', 2, S.preparing);
  state.appendLog(S.installStarting);

  let installError: unknown = null;
  try {
    await installPayloads(state.payloadPaths(downloaded?.file ?? runtimeArchive), {
      spawnManaged: c.spawnManaged,
      verifiedRuntime: downloaded,
      isCancelled: () => state.shuttingDown,
      progress: (progress, text) => {
        state.update('installing', progress, text);
        state.appendLog(text);
      },
    });
  } catch (error) {
    installError = error;
  }
  // Unpacked into runtimes/<fingerprint>; the downloaded archive is no longer needed.
  if (downloaded && !installError) await rm(downloaded.file, { force: true });
  if (installError) {
    if (state.isInstalled()) await restartOldService(state);
    throw installError;
  }

  state.status.installed = state.isInstalled();
  state.update('starting', 92, S.runtimeReadyStarting);
  try {
    await startServer(state);
  } catch (startError) {
    // The app is quitting and stopped it: that says nothing about the new version.
    if (state.shuttingDown) throw startError;
    const reason = errorText(startError);
    // A process that cannot be stopped may still hold the data files: nothing is restored over it.
    try {
      await stopServer(state);
    } catch (stopError) {
      throw new Error(S.rollbackStopFailed(reason, errorText(stopError)));
    }
    let restored: boolean;
    try {
      restored = restorePrevious(c.layout);
    } catch (error) {
      throw new Error(S.rollbackRestoreFailed(reason, errorText(error)));
    }
    if (!restored) throw startError;
    if (dataBackup) {
      try {
        const restore = restoreLocalData(c.dataRoot, dataBackup);
        state.restoring = restore.catch(() => {});
        await restore;
      } catch (error) {
        throw new Error(S.rollbackDataFailed(reason, errorText(error)));
      }
    }
    state.appendLog(S.rolledBackLog(reason));
    try {
      await startServer(state);
    } catch (rollbackError) {
      throw new Error(S.rollbackStartFailed(reason, errorText(rollbackError)));
    }
    throw new Error(S.rolledBack(reason));
  }
  await pruneOldReleases(c.layout);
  await pruneDataBackups(path.join(c.root, 'backups'));
}

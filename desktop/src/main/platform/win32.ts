// Windows: frameless window with the injected 32px title bar, close confirm, Job Object,
// Credential Manager, Downloads folder + Edge-style download flyout.
import { app } from 'electron';
import path from 'node:path';
import { findStaleServerWindows, killStaleWindows, spawnWindowsJob } from '../process/index.ts';
import { installWin32 } from '../update/install/index.ts';
import { downloadsDir, iconFrom, nativeCredentialStore, uniqueDownloadPath } from './common.ts';
import { createDownloadFlyout } from './download-flyout.ts';
import { loadNative } from './native-loader.ts';
import type { CloseDecision, PlatformAttach, ShellPlatform } from './types.ts';

/** Non-macOS close: a remembered choice runs directly, otherwise the HTML confirm window. */
export function closeDecisionFromPref(pref: 'minimize' | 'exit' | null): CloseDecision {
  if (pref === 'minimize') return 'hide';
  return pref ?? 'ask';
}

/** CW_USEDEFAULT-like cascade: main windows are not centred on Windows/Linux. */
export function cascadePosition(index: number, workArea: { x: number; y: number; width: number; height: number }, size: { width: number; height: number }) {
  const step = 26;
  const slot = index % 8;
  const x = workArea.x + step * (slot + 1);
  const y = workArea.y + step * (slot + 1);
  return {
    x: Math.round(Math.max(workArea.x, Math.min(x, workArea.x + workArea.width - size.width))),
    y: Math.round(Math.max(workArea.y, Math.min(y, workArea.y + workArea.height - size.height))),
  };
}

export function createWin32Adapter(): ShellPlatform {
  let deps: PlatformAttach | null = null;
  const native = () => {
    if (!deps) throw new Error('platform not attached');
    return loadNative(deps.resourceDir, deps.appRoot);
  };
  const flyout = createDownloadFlyout(() => deps?.sharedDir ?? '', () => app.getLocale());
  return {
    target: 'windows-x86_64',
    name: 'windows',
    chromeVariant: 'windows',
    bundleKind: 'nsis',
    trayMenuMode: 'native',
    registersProtocolAtRuntime: true,
    restoresOnActivate: false,
    mainWindowOptions(size) {
      return { width: size.width, height: size.height, frame: false };
    },
    mainWindowPosition: cascadePosition,
    onCloseRequested: closeDecisionFromPref,
    handleDownload(item, win) {
      item.setSavePath(uniqueDownloadPath(downloadsDir(), item.getFilename()));
      flyout.track(item, win);
    },
    // Credential Manager names an entry by its account key alone: the service is not used.
    credentialStore: () => nativeCredentialStore(native, ''),
    spawnManaged: (cmd, args, opts) => spawnWindowsJob(cmd, args, opts, native()),
    findStaleServer: (root) => findStaleServerWindows(root, native()),
    killStaleServer: killStaleWindows,
    installUpdate: installWin32,
    trayIcon: (dirs) => iconFrom(dirs, ['icon.ico', '32x32.png', 'icon.png']),
    pathInputs(electronApp) {
      const local = process.env.LOCALAPPDATA ?? path.join(electronApp.getPath('home'), 'AppData', 'Local');
      return { localAppData: local, cache: local };
    },
    offscreenFramesOnGpu: false,
    // The Windows runtime ships Chromium's headless shell; skill scripts render without the relay.
    relaysSkillRendering: false,
    attach(next) {
      deps = next;
    },
  };
}

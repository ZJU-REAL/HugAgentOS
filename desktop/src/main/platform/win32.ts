// Windows: frameless window with the injected 32px title bar, close confirm, Job Object,
// Credential Manager, Downloads folder + Edge-style download flyout.
import { app, type BrowserWindow, type DownloadItem } from 'electron';
import path from 'node:path';
import type { CloseDecision, Size } from '../contracts/index.ts';
import { findStaleServerWindows, killStaleWindows, spawnWindowsJob } from '../process/index.ts';
import { installWin32 } from '../update/install/index.ts';
import { downloadsDir, iconFrom, lazyCredentialStore, uniqueDownloadPath } from './common.ts';
import { createDownloadFlyout } from './download-flyout.ts';
import { loadNative } from './native-loader.ts';
import type { PlatformAttach, ShellPlatform } from './types.ts';

/** Non-macOS close: a remembered choice runs directly, otherwise the HTML confirm window. */
export function closeDecisionFromPref(pref: 'minimize' | 'exit' | null): CloseDecision {
  if (pref === 'minimize') return 'minimize-to-tray';
  if (pref === 'exit') return 'exit';
  return 'ask';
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

export function createWin32Adapter(arch: string): ShellPlatform {
  let deps: PlatformAttach | null = null;
  const native = () => {
    if (!deps) throw new Error('platform not attached');
    return loadNative(deps.resourceDir, deps.appRoot);
  };
  const flyout = createDownloadFlyout(() => deps?.sharedDir ?? '', () => app.getLocale());
  return {
    os: 'win32',
    arch,
    target: 'windows-x86_64',
    name: 'windows',
    chromeVariant: 'windows',
    bundleKind: 'nsis',
    quickAskAccelerator: 'Control+Shift+Space',
    trayMenuMode: 'native',
    registersProtocolAtRuntime: true,
    restoresOnActivate: false,
    configureBeforeReady() {},
    mainWindowOptions(size: Size) {
      return { width: size.width, height: size.height, frame: false };
    },
    mainWindowPosition: cascadePosition,
    installAppMenu() {
      // Menus live in the injected in-window title bar; no native menu bar or accelerators.
    },
    onCloseRequested: (_win: BrowserWindow, pref) => closeDecisionFromPref(pref),
    handleDownload(item: DownloadItem, win: BrowserWindow) {
      item.setSavePath(uniqueDownloadPath(downloadsDir(), item.getFilename()));
      flyout.track(item, win);
    },
    credentialStore: lazyCredentialStore(() => {
      const n = native();
      return { read: (k) => n.credentialRead(k), write: (k, v) => n.credentialWrite(k, v), delete: (k) => n.credentialDelete(k) };
    }),
    spawnManaged: (cmd, args, opts) => spawnWindowsJob(cmd, args, opts, native()),
    findStaleServer: (root) => findStaleServerWindows(root, native()),
    killStaleServer: killStaleWindows,
    installUpdate: installWin32,
    trayIcon: (dirs) => iconFrom(dirs, ['icon.ico', '32x32.png', 'icon.png']),
    pathInputs(electronApp) {
      return {
        localAppData: process.env.LOCALAPPDATA ?? path.join(electronApp.getPath('home'), 'AppData', 'Local'),
        cache: process.env.LOCALAPPDATA ?? path.join(electronApp.getPath('home'), 'AppData', 'Local'),
      };
    },
    attach(next) {
      deps = next;
    },
  };
}

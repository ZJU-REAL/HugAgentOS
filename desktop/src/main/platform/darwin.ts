// macOS: traffic-light overlay, native app menu, close = hide, Save panel downloads, Keychain.
import { BrowserWindow, dialog, nativeImage, type DownloadItem } from 'electron';
import { existsSync, statSync } from 'node:fs';
import path from 'node:path';
import type { CloseDecision, Size } from '../contracts/index.ts';
import { installDarwin } from '../update/install/index.ts';
import { installAppMenu, type AppMenuContext } from '../menu/install-app-menu.ts';
import { downloadsDir, firstExisting, lazyCredentialStore, posixSpawn } from './common.ts';
import { loadNative } from './native-loader.ts';
import { findStaleServerPs, killStalePosix } from '../process/index.ts';
import { electronTrafficLights, windowSpecs } from '../windows/specs.ts';
import type { PlatformAttach, ShellPlatform } from './types.ts';

export const MAC_TRAFFIC_LIGHTS = electronTrafficLights(windowSpecs.main.trafficLightPosition.macos);

/** Last directory chosen in the Save panel during this run. */
let lastDir: string | null = null;

export function darwinDownload(item: DownloadItem, win: BrowserWindow | null): void {
  const fileName = item.getFilename() || 'download';
  const start = lastDir && existsSync(lastDir) && statSync(lastDir).isDirectory() ? lastDir : downloadsDir();
  const options = { defaultPath: path.join(start, fileName) };
  const chosen = win && !win.isDestroyed() ? dialog.showSaveDialogSync(win, options) : dialog.showSaveDialogSync(options);
  if (!chosen) {
    item.cancel();
    return;
  }
  item.setSavePath(chosen);
  lastDir = path.dirname(chosen);
}

export function createDarwinAdapter(arch: string): ShellPlatform {
  let deps: PlatformAttach | null = null;
  const native = () => {
    if (!deps) throw new Error('platform not attached');
    return loadNative(deps.resourceDir, deps.appRoot);
  };
  return {
    os: 'darwin',
    arch,
    target: arch === 'arm64' ? 'darwin-aarch64' : 'darwin-x86_64',
    name: 'macos',
    chromeVariant: 'mac',
    bundleKind: 'app',
    quickAskAccelerator: 'Control+Shift+Space',
    trayMenuMode: 'popup',
    registersProtocolAtRuntime: false,
    restoresOnActivate: true,
    configureBeforeReady() {},
    mainWindowOptions(size: Size) {
      return {
        width: size.width,
        height: size.height,
        frame: true,
        titleBarStyle: 'hidden',
        trafficLightPosition: { ...MAC_TRAFFIC_LIGHTS },
      };
    },
    // NSWindow -center, same as tao when no position is given.
    mainWindowPosition: () => null,
    installAppMenu(ctx: unknown) {
      installAppMenu(ctx as AppMenuContext);
    },
    onCloseRequested(): CloseDecision {
      return 'hide';
    },
    handleDownload: darwinDownload,
    credentialStore: lazyCredentialStore(() => {
      const n = native();
      return { read: (k) => n.credentialRead(k), write: (k, v) => n.credentialWrite(k, v), delete: (k) => n.credentialDelete(k) };
    }),
    spawnManaged: posixSpawn,
    findStaleServer: findStaleServerPs,
    killStaleServer: killStalePosix,
    installUpdate: installDarwin,
    trayIcon(iconDirs: string[]) {
      // tray-icon sizes the default window icon to 18pt; keep a 2x representation for Retina.
      const file = firstExisting(iconDirs, ['128x128@2x.png', '128x128.png', 'icon.png']);
      if (!file) return nativeImage.createEmpty();
      const source = nativeImage.createFromPath(file);
      const icon = source.resize({ width: 18, height: 18, quality: 'best' });
      icon.addRepresentation({ scaleFactor: 2, buffer: source.resize({ width: 36, height: 36, quality: 'best' }).toPNG() });
      return icon;
    },
    pathInputs(app) {
      return { localAppData: null, cache: path.join(app.getPath('home'), 'Library', 'Caches') };
    },
    attach(next) {
      deps = next;
    },
  };
}

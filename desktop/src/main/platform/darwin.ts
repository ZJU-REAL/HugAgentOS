// macOS: traffic-light overlay, native app menu, close = hide, Save panel downloads, Keychain.
import { nativeImage, type DownloadItem } from 'electron';
import { existsSync, statSync } from 'node:fs';
import path from 'node:path';
import { installDarwin } from '../update/install/index.ts';
import { installAppMenu } from '../menu/install-app-menu.ts';
import { downloadsDir, firstExisting, nativeCredentialStore } from './common.ts';
import { loadNative } from './native-loader.ts';
import { findStaleServerPs, killStalePosix, spawnPosixGroup } from '../process/index.ts';
import { electronTrafficLights, windowSpecs } from '../windows/specs.ts';
import type { PlatformAttach, ShellPlatform, Size } from './types.ts';

const MAC_TRAFFIC_LIGHTS = electronTrafficLights(windowSpecs.main.trafficLightPosition.macos);

/** Last directory chosen in the Save panel during this run. */
let lastDir: string | null = null;

/** Electron's own Save panel: a synchronous one would stop the proxy and every open stream. */
function darwinDownload(item: DownloadItem): void {
  const start = lastDir && existsSync(lastDir) && statSync(lastDir).isDirectory() ? lastDir : downloadsDir();
  item.setSaveDialogOptions({ defaultPath: path.join(start, item.getFilename() || 'download') });
  item.once('done', (_event, state) => {
    if (state === 'completed') lastDir = path.dirname(item.getSavePath());
  });
}

export function createDarwinAdapter(arch: string): ShellPlatform {
  let deps: PlatformAttach | null = null;
  const attached = () => {
    if (!deps) throw new Error('platform not attached');
    return deps;
  };
  const native = () => loadNative(attached().resourceDir, attached().appRoot);
  return {
    target: arch === 'arm64' ? 'darwin-aarch64' : 'darwin-x86_64',
    name: 'macos',
    chromeVariant: 'mac',
    bundleKind: 'app',
    trayMenuMode: 'popup',
    registersProtocolAtRuntime: false,
    restoresOnActivate: true,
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
    installAppMenu,
    onCloseRequested: () => 'hide',
    handleDownload: darwinDownload,
    credentialStore: ({ keychainService }) => nativeCredentialStore(native, keychainService),
    spawnManaged: spawnPosixGroup,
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
    offscreenFramesOnGpu: true,
    relaysSkillRendering: true,
    attach(next) {
      deps = next;
    },
  };
}

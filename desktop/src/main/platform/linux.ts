// Linux (AppImage/deb): frameless window with
// the injected title bar, secret-tool credentials, WebKitGTK-style silent downloads.
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';
import type { CredentialStore } from '../contracts/index.ts';
import { installAppImage } from '../update/install/index.ts';
import { downloadsDir, iconFrom, uniqueDownloadPath } from './common.ts';
import { findStaleServerProc, killStalePosix, spawnPosixGroup } from '../process/index.ts';
import type { ShellPlatform } from './types.ts';
import { cascadePosition, closeDecisionFromPref } from './win32.ts';

/**
 * Linux credential store: libsecret's CLI, secrets only through stdin. Entries carry the brand's
 * `service` attribute (Brand.secretService, "HugAgentOS" for HugAgentOS) and the account key.
 */
export function secretToolStore(service: string): CredentialStore {
  return {
    read(key) {
      const out = spawnSync('secret-tool', ['lookup', 'service', service, 'account', key], { encoding: 'utf8' });
      if (out.error) throw new Error('System Secret Service is unavailable');
      if (out.status !== 0) return null;
      return out.stdout.replace(/\n+$/, '');
    },
    write(key, token) {
      const out = spawnSync('secret-tool', ['store', `--label=${service} desktop session`, 'service', service, 'account', key], { input: token, stdio: ['pipe', 'ignore', 'ignore'] });
      if (out.error) throw new Error('System Secret Service is unavailable');
      if (out.status !== 0) throw new Error('System Secret Service refused persistence');
    },
    delete(key) {
      const out = spawnSync('secret-tool', ['clear', 'service', service, 'account', key], { stdio: 'ignore' });
      if (out.error) throw new Error('System Secret Service is unavailable');
      if (out.status !== 0 && out.status !== 1) throw new Error('Credential deletion failed');
    },
  };
}

function isAppImage(): boolean {
  return !!process.env.APPIMAGE && existsSync(process.env.APPIMAGE);
}

export function createLinuxAdapter(arch: string): ShellPlatform {
  return {
    target: arch === 'arm64' ? 'linux-aarch64' : 'linux-x86_64',
    name: 'linux',
    chromeVariant: 'windows',
    bundleKind: 'appimage',
    trayMenuMode: 'native',
    registersProtocolAtRuntime: true,
    restoresOnActivate: false,
    mainWindowOptions(size) {
      return { width: size.width, height: size.height, frame: false, autoHideMenuBar: true };
    },
    mainWindowPosition: cascadePosition,
    onCloseRequested: closeDecisionFromPref,
    handleDownload(item) {
      item.setSavePath(uniqueDownloadPath(downloadsDir(), item.getFilename()));
    },
    credentialStore: ({ secretService }) => secretToolStore(secretService),
    spawnManaged: spawnPosixGroup,
    findStaleServer: (root, port) => findStaleServerProc(root, port),
    killStaleServer: killStalePosix,
    // The AppImage's mount goes away with this process: start the file itself.
    relaunchOptions: () => (isAppImage() ? { execPath: process.env.APPIMAGE, args: process.argv.slice(1) } : undefined),
    // Linux builds auto-update only as an AppImage (the linux-x86_64 manifest entry is always
    // the AppImage), never via dpkg.
    installUpdate: (pkg) => {
      if (isAppImage()) return installAppImage(pkg);
      return Promise.reject(new Error('automatic update is only available for the AppImage build'));
    },
    trayIcon: (dirs) => iconFrom(dirs, ['32x32.png', '64x64.png', 'icon.png']),
    pathInputs(electronApp) {
      return { localAppData: null, cache: process.env.XDG_CACHE_HOME || path.join(electronApp.getPath('home'), '.cache') };
    },
    offscreenFramesOnGpu: false,
    relaysSkillRendering: true,
  };
}

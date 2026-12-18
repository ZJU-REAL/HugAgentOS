// Filesystem layout. Installed clients keep their data under these paths: do not move them.
//
// Directory roots:
//   configDir          = <config root>/<identifier>
//   localDataDir       = <local data root>/<identifier>
//   cacheDir           = <cache root>/<identifier>
//   local-server root  = localDataDir/local-server
//   business data      = ~/<data dir name> (default ~/.hugagent; Windows: <local-server root>/data)
//   capsRoot           = parent of the local-server root (AppPaths.capsRoot)
// Roots per OS: Windows %APPDATA% / %LOCALAPPDATA% / %LOCALAPPDATA%; macOS
// ~/Library/Application Support (config and local data) / ~/Library/Caches; Linux
// $XDG_CONFIG_HOME|~/.config / $XDG_DATA_HOME|~/.local/share / $XDG_CACHE_HOME|~/.cache.
import path from 'node:path';
import type { AppPaths } from '../contracts/index.ts';

export type DesktopOs = 'macos' | 'windows' | 'linux';

export interface PathInputs {
  appData: string; // electron app.getPath('appData')
  localAppData: string | null; // %LOCALAPPDATA% on Windows, null elsewhere
  cache: string; // OS cache root (Library/Caches, %LOCALAPPDATA%, ~/.cache)
  home: string;
  resourceDir: string;
  isPackaged: boolean;
  /** Linux local-data root; defaults to $XDG_DATA_HOME or ~/.local/share. */
  localData?: string;
  /** Bundle identifier: the brand's (JX_APP_IDENTIFIER). */
  identifier: string;
  /** Business data directory under home on macOS and Linux: the brand's (JX_DATA_DIR_NAME). */
  dataDirName: string;
  /**
   * Test hook (HUGAGENT_DESKTOP_TEST_ROOT): when non-blank, every per-user root moves under it so
   * end-to-end runs never touch the real profile, data dir or caches:
   * appData → AppData, localAppData → LocalAppData (only where the OS has one), cache → Cache,
   * home → home, localData → LocalData.
   */
  profileRoot?: string;
}

/** Applies `profileRoot`; inputs without one are returned unchanged. */
function underProfileRoot(input: PathInputs, os: DesktopOs): PathInputs {
  const root = input.profileRoot?.trim();
  if (!root) return input;
  const p = os === 'windows' ? path.win32 : path.posix;
  return {
    ...input,
    appData: p.join(root, 'AppData'),
    localAppData: input.localAppData !== null ? p.join(root, 'LocalAppData') : null,
    cache: p.join(root, 'Cache'),
    home: p.join(root, 'home'),
    localData: p.join(root, 'LocalData'),
  };
}

function xdg(value: string | undefined, fallback: string): string {
  // Relative XDG values are ignored.
  return value && path.posix.isAbsolute(value) ? value : fallback;
}

export function localDataRoot(input: PathInputs, os: DesktopOs): string {
  if (input.localData) return input.localData;
  if (os === 'windows') return input.localAppData ?? input.appData;
  if (os === 'macos') return input.appData;
  return xdg(process.env.XDG_DATA_HOME, path.posix.join(input.home, '.local', 'share'));
}

export function resolvePaths(raw: PathInputs, os: DesktopOs): AppPaths {
  const input = underProfileRoot(raw, os);
  const p = os === 'windows' ? path.win32 : path.posix;
  const identifier = input.identifier;
  const configDir = p.join(input.appData, identifier);
  const cacheDir = p.join(input.cache, identifier);
  const localDataDir = p.join(localDataRoot(input, os), identifier);
  const localServerRoot = p.join(localDataDir, 'local-server');
  const localServerDataDir = os === 'windows' ? p.join(localServerRoot, 'data') : p.join(input.home, input.dataDirName);
  const capsRoot = p.dirname(localServerRoot);
  const resourceDir = input.resourceDir;
  return {
    configDir,
    localDataDir,
    cacheDir,
    localServerRoot,
    localServerDataDir,
    capsRoot,
    resourceDir,
    // Packaged: the frontend ships as resources/web; the shell pages ship beside it.
    // Development: resourceDir is desktop/, the frontend dist is src/frontend/dist.
    webDir: input.isPackaged ? p.join(resourceDir, 'web') : p.join(resourceDir, '..', 'src', 'frontend', 'dist'),
    sharedDir: p.join(resourceDir, 'shared'),
    homeDir: input.home,
    electronUserData: p.join(configDir, 'electron'),
  };
}

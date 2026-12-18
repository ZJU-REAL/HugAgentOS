// Filesystem layout, unchanged from earlier releases so upgrades keep their data.
//
// Directory roots:
//   configDir          = <config root>/<identifier>
//   localDataDir       = <local data root>/<identifier>
//   cacheDir           = <cache root>/<identifier>
//   local-server root  = localDataDir/local-server
//   HUGAGENT_CAPS_ROOT = parent of the local-server root
// Roots per OS: Windows %APPDATA% / %LOCALAPPDATA% / %LOCALAPPDATA%; macOS
// ~/Library/Application Support (config and local data) / ~/Library/Caches; Linux
// $XDG_CONFIG_HOME|~/.config / $XDG_DATA_HOME|~/.local/share / $XDG_CACHE_HOME|~/.cache.
import fs from 'node:fs';
import path from 'node:path';
import type { AppPaths } from '../contracts/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { DEFAULT_APP_IDENTIFIER } from './brand.ts';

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
  /** Bundle identifier; defaults to the brand's (JX_APP_IDENTIFIER) or com.hugagent.desktop. */
  identifier?: string;
  /** Skip the one-time ~/.hugagent data migration (pure resolution, used by tests/tools). */
  skipDataMigration?: boolean;
  /**
   * Test hook (HUGAGENT_DESKTOP_TEST_ROOT): when non-blank, every per-user root moves under it so
   * end-to-end runs never touch the real profile, data dir (~/.hugagent) or caches:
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
  // Relative XDG values are ignored (unchanged from 1.0.x).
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
  const identifier = input.identifier ?? DEFAULT_APP_IDENTIFIER;
  const configDir = p.join(input.appData, identifier);
  const cacheDir = p.join(input.cache, identifier);
  const localDataDir = p.join(localDataRoot(input, os), identifier);
  const localServerRoot = p.join(localDataDir, 'local-server');
  const localServerDataDir = resolveLocalServerDataDir(localServerRoot, input.home || null, os, !input.skipDataMigration);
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

/**
 * On macOS/Linux business data lives in
 * ~/.hugagent (moved there once from <root>/data); Windows keeps <root>/data.
 */
export function resolveLocalServerDataDir(
  runtimeRoot: string,
  homeDir: string | null,
  os: DesktopOs,
  migrate = true,
): string {
  const p = os === 'windows' ? path.win32 : path.posix;
  const legacy = p.join(runtimeRoot, 'data');
  if (os === 'windows' || !homeDir) return legacy;
  const preferred = p.join(homeDir, '.hugagent');
  if (!migrate) return preferred;
  try {
    migrateLegacyDataDir(legacy, preferred);
  } catch (error) {
    console.error(sessionStrings.dataDirMigrationFailed(errorText(error)));
    return legacy;
  }
  return preferred;
}

/** Move the legacy data dir to its preferred location once. Throws a phrased message on failure. */
export function migrateLegacyDataDir(legacy: string, preferred: string): void {
  if (!fs.existsSync(legacy) || legacy === preferred) return;
  const parent = path.dirname(preferred);
  if (!parent || parent === preferred) throw new Error(sessionStrings.dataDirNoParent(preferred));
  try {
    fs.mkdirSync(parent, { recursive: true });
  } catch (error) {
    throw new Error(sessionStrings.dataDirCreateFailed(parent, errorText(error)));
  }
  if (fs.existsSync(preferred)) {
    let isEmpty: boolean;
    try {
      isEmpty = fs.readdirSync(preferred).length === 0;
    } catch (error) {
      throw new Error(sessionStrings.dataDirReadFailed(preferred, errorText(error)));
    }
    if (!isEmpty) {
      console.error(sessionStrings.dataDirKeepsPreferred(preferred, legacy));
      return;
    }
    try {
      fs.rmdirSync(preferred);
    } catch (error) {
      throw new Error(sessionStrings.dataDirRemoveEmptyFailed(preferred, errorText(error)));
    }
  }
  try {
    fs.renameSync(legacy, preferred);
  } catch (error) {
    throw new Error(sessionStrings.dataDirMoveFailed(legacy, preferred, errorText(error)));
  }
}

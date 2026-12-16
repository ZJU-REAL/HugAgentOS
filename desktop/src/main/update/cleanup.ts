// Remove expired installer temp dirs (`<app>-<version>-updater-*`) of this app.
import { readdir, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export const INSTALLER_TEMP_MARKER = '-updater-';
/** 多久之前留下的就算上一轮的残骸。装机是分钟级的事，一小时足够宽。 */
export const STALE_INSTALLER_AGE_MS = 60 * 60 * 1000;

/**
 * What this run leaves behind (a failed install) is removed by a later run. Never rejects.
 */
export async function sweepStaleInstallers(appName: string, dir: string = tmpdir(), now: number = Date.now()): Promise<void> {
  let names: string[];
  try {
    names = await readdir(dir);
  } catch {
    return;
  }
  const prefix = `${appName.toLowerCase()}-`;
  const keepAfter = now - STALE_INSTALLER_AGE_MS;
  await Promise.all(names.map(async (original) => {
    const name = original.toLowerCase();
    if (!name.startsWith(prefix) || !name.includes(INSTALLER_TEMP_MARKER)) return;
    const path = join(dir, original);
    try {
      if ((await stat(path)).mtimeMs >= keepAfter) return;
      await rm(path, { recursive: true, force: true });
    } catch {
      // Already gone or not ours to remove.
    }
  }));
}

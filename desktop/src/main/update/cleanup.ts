// Remove expired installer temp dirs (`<app>-<version>-updater-*`) of this app.
import { readdirSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export const INSTALLER_TEMP_MARKER = '-updater-';
/** 多久之前留下的就算上一轮的残骸。装机是分钟级的事，一小时足够宽。 */
export const STALE_INSTALLER_AGE_MS = 60 * 60 * 1000;

export function sweepStaleInstallers(appName: string, dir: string = tmpdir(), now: number = Date.now()): void {
  let names: string[];
  try {
    names = readdirSync(dir);
  } catch {
    return;
  }
  const prefix = `${appName.toLowerCase()}-`;
  const keepAfter = now - STALE_INSTALLER_AGE_MS;
  for (const original of names) {
    const name = original.toLowerCase();
    if (!name.startsWith(prefix) || !name.includes(INSTALLER_TEMP_MARKER)) continue;
    const path = join(dir, original);
    try {
      if (statSync(path).mtimeMs >= keepAfter) continue;
      rmSync(path, { recursive: true, force: true });
    } catch {
      // Already gone or not ours to remove.
    }
  }
}

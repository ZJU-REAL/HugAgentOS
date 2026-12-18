// AppImage: atomically replace the running AppImage file, then relaunch it.
import { chmod, copyFile, rename, rm, stat } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { app } from 'electron';

export async function installAppImage(pkg: string): Promise<never> {
  const target = process.env.APPIMAGE;
  if (!target) throw new Error('APPIMAGE is not set; only the AppImage build updates itself');
  const mode = (await stat(target)).mode & 0o7777;
  // Same directory = same filesystem, so the final rename is atomic.
  const staging = join(dirname(target), `.${basename(target)}.update-${process.pid}`);
  try {
    await copyFile(pkg, staging);
    await chmod(staging, mode | 0o111);
    await rename(staging, target);
  } catch (error) {
    await rm(staging, { force: true });
    throw error;
  }
  app.relaunch({ execPath: target, args: process.argv.slice(1) });
  app.exit(0);
  return new Promise<never>(() => {});
}

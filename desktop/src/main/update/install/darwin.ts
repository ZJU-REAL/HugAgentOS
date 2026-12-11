// macOS: unpack `<App>.app.tar.gz` next to the running bundle (same volume), require the new
// bundle to satisfy the running bundle's code-signing designated requirement, swap the two with
// renames (admin prompt via AppleScript when the folder is not writable), then relaunch.
import { lstatSync } from 'node:fs';
import { mkdir, mkdtemp, readdir, rename, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { app } from 'electron';
import { run } from './run.ts';

/** `<bundle>.app/Contents/MacOS/<exe>` → `<bundle>.app`. */
export function bundlePath(execPath: string): string {
  const bundle = resolve(execPath, '..', '..', '..');
  if (!bundle.endsWith('.app')) throw new Error(`not running from an application bundle: ${execPath}`);
  return bundle;
}

/** A writable temp directory on the bundle's volume, so renames stay atomic. */
async function sameVolumeTemp(bundle: string, prefix: string): Promise<string> {
  const device = (await stat(dirname(bundle))).dev;
  for (const base of [dirname(bundle), tmpdir()]) {
    try {
      const dir = await mkdtemp(join(base, prefix));
      if ((await stat(dir)).dev === device) return dir;
      await rm(dir, { recursive: true, force: true });
    } catch {
      // Not writable: try the next location.
    }
  }
  throw new Error(`no writable temporary directory on the volume of ${bundle}`);
}

async function designatedRequirement(bundle: string): Promise<string | null> {
  try {
    const output = await run('/usr/bin/codesign', ['-d', '-r-', bundle]);
    const line = output.split('\n').find((item) => item.startsWith('designated => '));
    const requirement = line?.slice('designated => '.length).trim();
    // An ad-hoc signature's requirement is its own cdhash, which no new build can meet.
    return requirement && !requirement.startsWith('cdhash ') ? requirement : null;
  } catch {
    return null; // Unsigned local build: the minisign check is the only gate.
  }
}

export async function verifyReplacement(current: string, next: string): Promise<void> {
  const requirement = await designatedRequirement(current);
  if (!requirement) return;
  await run('/usr/bin/codesign', ['--verify', '--deep', '--strict', `-R=${requirement}`, next]);
}

function shellQuote(value: string): string {
  return `'${value.replaceAll("'", "'\\''")}'`;
}

export async function installDarwin(pkg: string): Promise<never> {
  const bundle = bundlePath(process.execPath);
  const work = await sameVolumeTemp(bundle, '.hugagent-update-');
  try {
    const extracted = join(work, 'new');
    await mkdir(extracted);
    // One `.app` root (publish-desktop.py validates the archive); strip it.
    await run('/usr/bin/tar', ['-xzf', pkg, '-C', extracted, '--strip-components', '1', '--no-same-owner']);
    if (!(await readdir(join(extracted, 'Contents'))).includes('Info.plist')) {
      throw new Error('update archive has no application bundle');
    }
    await verifyReplacement(bundle, extracted);
    const backup = join(work, 'current');
    try {
      await rename(bundle, backup);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EACCES' && (error as NodeJS.ErrnoException).code !== 'EPERM') throw error;
      const script = `rm -rf ${shellQuote(bundle)} && mv -f ${shellQuote(extracted)} ${shellQuote(bundle)}`;
      await run('/usr/bin/osascript', ['-e', `do shell script "${script.replaceAll('\\', '\\\\').replaceAll('"', '\\"')}" with administrator privileges`]);
    }
    if (lstatSync(backup, { throwIfNoEntry: false })) {
      try {
        await rename(extracted, bundle);
      } catch (error) {
        await rename(backup, bundle);
        throw error;
      }
    }
    await run('/usr/bin/touch', [bundle]).catch(() => '');
  } finally {
    await rm(work, { recursive: true, force: true }).catch(() => {});
  }
  app.relaunch({ execPath: process.execPath, args: process.argv.slice(1) });
  app.exit(0);
  return new Promise<never>(() => {});
}

// Directory layout of the installed payload. Windows keeps paths short (`r/s`, `r/p` and
// 32-character ids) to stay under MAX_PATH; other systems use the readable names.
import { existsSync, readdirSync } from 'node:fs';
import { arch, platform } from 'node:os';
import path from 'node:path';
import type { PayloadTarget } from '../contracts/index.ts';

export type SupportedTarget = Exclude<PayloadTarget, 'unsupported'>;

/** Root plus which layout the OS uses. */
export interface Layout {
  root: string;
  windows: boolean;
}

/** The OS/CPU pair of this process, for callers that do not get it from platform/. */
export function hostTarget(): PayloadTarget {
  const key = `${platform()}-${arch()}`;
  const table: Record<string, SupportedTarget> = {
    'win32-x64': 'windows-x86_64',
    'darwin-arm64': 'darwin-aarch64',
    'darwin-x64': 'darwin-x86_64',
    'linux-x64': 'linux-x86_64',
    'linux-arm64': 'linux-aarch64',
  };
  return table[key] ?? 'unsupported';
}

/** Whether the packaged resources carry the offline server (thin bundles do not). */
export function bundleHasPayload(resourceDir: string): boolean {
  return (
    existsSync(path.join(resourceDir, 'server-ce-manifest.json')) &&
    existsSync(path.join(resourceDir, 'runtime-manifest.json'))
  );
}

/** Windows uses the short layout. A thin bundle never installs, so its layout is moot. */
export function isWindowsTarget(target: PayloadTarget): boolean {
  return target === 'windows-x86_64';
}

export function releasesRoot(layout: Layout): string {
  return path.join(layout.root, layout.windows ? 'r' : 'releases');
}

export function sourcesRoot(layout: Layout): string {
  return path.join(releasesRoot(layout), layout.windows ? 's' : 'sources');
}

export function runtimesRoot(layout: Layout): string {
  return path.join(releasesRoot(layout), layout.windows ? 'p' : 'runtimes');
}

export function storageId(layout: Layout, id: string): string {
  return layout.windows ? id.slice(0, 32) : id;
}

export function sourceReleaseDir(layout: Layout, id: string): string {
  return path.join(sourcesRoot(layout), storageId(layout, id));
}

export function runtimeReleaseDir(layout: Layout, id: string): string {
  return path.join(runtimesRoot(layout), storageId(layout, id));
}

export function activePath(layout: Layout): string {
  return path.join(layout.root, 'active.json');
}

export function previousPath(layout: Layout): string {
  return path.join(layout.root, 'previous.json');
}

export function isDir(target: string): boolean {
  try {
    readdirSync(target);
    return true;
  } catch {
    return false;
  }
}

// Directory layout of the installed payload. Windows keeps paths short (`r/s`, `r/p` and
// 32-character ids) to stay under MAX_PATH; other systems use the readable names.
import { existsSync, readdirSync } from 'node:fs';
import path from 'node:path';
import type { PayloadTarget } from '../contracts/index.ts';

/** Root plus which layout the OS uses. */
export interface Layout {
  root: string;
  windows: boolean;
}

/** File name of the packaged runtime archive, as runtime-manifest.json names it. */
export const RUNTIME_ARCHIVE = 'runtime-core.tar.gz';

/** The offline server's packaged resources (scripts/prepare-bundle.mjs, scripts/build-runtime.mjs). */
export interface BundleResources {
  sourceArchive: string;
  sourceManifest: string;
  runtimeArchive: string;
  runtimeManifest: string;
}

export function bundleResources(resourceDir: string): BundleResources {
  return {
    sourceArchive: path.join(resourceDir, 'server-ce.zip'),
    sourceManifest: path.join(resourceDir, 'server-ce-manifest.json'),
    runtimeArchive: path.join(resourceDir, RUNTIME_ARCHIVE),
    runtimeManifest: path.join(resourceDir, 'runtime-manifest.json'),
  };
}

/** Whether the packaged resources carry the offline server (thin bundles do not). */
export function bundleHasPayload(resourceDir: string): boolean {
  const resources = bundleResources(resourceDir);
  return existsSync(resources.sourceManifest) && existsSync(resources.runtimeManifest);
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

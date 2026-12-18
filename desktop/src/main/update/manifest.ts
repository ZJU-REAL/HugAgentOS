// Desktop update manifest (backend features/desktop/api/desktop.py, written by publish-desktop.py):
// GET <base>/api/v1/desktop/latest.json?target=<os>&arch=<arch>
// 204 → no update; 200 → `{version, notes, platforms: {"<os>-<arch>": {url, signature, …}}}`.
import type { PayloadTarget } from '../contracts/index.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import { updateStrings } from '../strings/update.ts';

export interface UpdateOffer {
  version: string;
  notes: string;
  url: string;
  /** base64 of the minisign signature file, as published (`<artifact>.sig`). */
  signature: string;
}

/** `{target}` / `{arch}` query values the release server expects. */
export function updaterTarget(target: PayloadTarget): { os: string; arch: string } {
  if (target === 'unsupported') throw new Error('unsupported platform');
  const [os, arch] = target.split('-') as [string, string];
  return { os, arch };
}

export function updateEndpoint(updateBase: string, target: PayloadTarget): URL {
  const { os, arch } = updaterTarget(target);
  const base = trimTrailingSlashes(updateBase);
  return new URL(`${base}/api/v1/desktop/latest.json?target=${os}&arch=${arch}`);
}

/** Semver precedence (major.minor.patch[-pre]); build metadata ignored. */
export function compareVersions(left: string, right: string): number {
  const parse = (value: string) => {
    const match = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/.exec(value.trim());
    if (!match) throw new Error(`invalid version: ${value}`);
    return { core: [Number(match[1]), Number(match[2]), Number(match[3])], pre: match[4]?.split('.') ?? [] };
  };
  const a = parse(left);
  const b = parse(right);
  for (let i = 0; i < 3; i += 1) {
    const diff = (a.core[i] ?? 0) - (b.core[i] ?? 0);
    if (diff) return Math.sign(diff);
  }
  if (!a.pre.length || !b.pre.length) return Number(!a.pre.length) - Number(!b.pre.length);
  for (let i = 0; i < Math.max(a.pre.length, b.pre.length); i += 1) {
    const x = a.pre[i];
    const y = b.pre[i];
    if (x === undefined) return -1;
    if (y === undefined) return 1;
    if (x === y) continue;
    const nx = /^\d+$/.test(x);
    const ny = /^\d+$/.test(y);
    if (nx && ny) return Math.sign(Number(x) - Number(y));
    if (nx !== ny) return nx ? -1 : 1;
    return x < y ? -1 : 1;
  }
  return 0;
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

/**
 * This platform's entry when its version is newer than `currentVersion`, otherwise null.
 * During the UOS transition, UOS entries keep the old clients' Ed25519 signature in `signature`
 * and carry the minisign one in `minisign_signature`.
 */
export function parseManifest(
  json: unknown,
  target: PayloadTarget,
  currentVersion: string,
): UpdateOffer | null {
  const release = record(json);
  const version = text(release?.version);
  if (!release || !version) throw new Error(updateStrings.manifestFieldMissing('version'));
  const { os, arch } = updaterTarget(target);
  const key = `${os}-${arch}`;
  const spec = record(record(release.platforms)?.[key]);
  if (!spec) throw new Error(updateStrings.manifestPlatformMissing(key));
  const url = text(spec.url);
  const signature = text(spec.minisign_signature) ?? text(spec.signature);
  if (!url) throw new Error(updateStrings.manifestFieldMissing('url'));
  if (!signature) throw new Error(updateStrings.manifestFieldMissing('signature'));
  const parsed = new URL(url);
  if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error(updateStrings.manifestUrlUnsupported(url));
  if (compareVersions(version, currentVersion) <= 0) return null;
  return {
    version: version.replace(/^v/, ''),
    notes: typeof release.notes === 'string' ? release.notes : '',
    url: parsed.toString(),
    signature,
  };
}

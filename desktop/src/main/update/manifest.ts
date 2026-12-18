// Desktop update manifest, unchanged on the server since 1.0.x:
// GET <base>/api/v1/desktop/latest.json?target={{target}}&arch={{arch}}
// 204 → no update; 200 → static `{version, notes, pub_date, platforms: {<os>-<arch>[-<kind>]: …}}`
// or dynamic `{version, url, signature, notes, pub_date}`. publish-desktop.py adds `sha256`,
// `size` and, for slim packages, `runtime` / `installer` sub-entries.
import type { PayloadTarget } from '../contracts/index.ts';
import { trimTrailingSlashes } from '../util/url.ts';

export type BundleKind = 'nsis' | 'app' | 'appimage' | 'deb';

export interface RuntimeEntry {
  fingerprint: string;
  sha256: string;
  size: number;
  archive: string;
}

export interface InstallerEntry {
  url: string;
  sha256: string;
  size: number;
}

export interface UpdateOffer {
  version: string;
  notes: string;
  pubDate: string | null;
  url: string;
  /** base64 of the minisign signature file, as published (`<artifact>.sig`). */
  signature: string;
  sha256: string | null;
  size: number | null;
  runtime: RuntimeEntry | null;
  installer: InstallerEntry | null;
}

const OS: Record<string, string> = { windows: 'windows', darwin: 'darwin', linux: 'linux' };

/** `{target}` / `{arch}` query values the release server expects. */
export function updaterTarget(target: PayloadTarget): { os: string; arch: string } {
  if (target === 'unsupported') throw new Error('unsupported platform');
  const [os, arch] = target.split('-') as [string, string];
  return { os: OS[os] ?? os, arch };
}

export function defaultBundleKind(target: PayloadTarget): BundleKind {
  if (target.startsWith('windows')) return 'nsis';
  if (target.startsWith('darwin')) return 'app';
  return 'appimage';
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

function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function runtimeEntry(value: unknown): RuntimeEntry | null {
  const spec = record(value);
  const fingerprint = text(spec?.fingerprint);
  const sha256 = text(spec?.sha256);
  const size = count(spec?.size);
  const archive = text(spec?.archive);
  if (!fingerprint || !sha256 || size === null || !archive) return null;
  return { fingerprint, sha256, size, archive };
}

function installerEntry(value: unknown): InstallerEntry | null {
  const spec = record(value);
  const url = text(spec?.url);
  const sha256 = text(spec?.sha256);
  const size = count(spec?.size);
  if (!url || !sha256 || size === null) return null;
  return { url, sha256, size };
}

/**
 * Selects this build's entry (`<os>-<arch>-<kind>` before `<os>-<arch>`) and returns it when its version is newer than `currentVersion`.
 * Some releases also carry `minisign_signature` next to a legacy `signature` read by older clients.
 */
export function parseManifest(
  json: unknown,
  target: PayloadTarget,
  currentVersion: string,
  kind: BundleKind = defaultBundleKind(target),
): UpdateOffer | null {
  const release = record(json);
  const version = text(release?.version);
  if (!release || !version) throw new Error('the `version` field was not found on the response');
  const { os, arch } = updaterTarget(target);
  const key = `${os}-${arch}`;
  let spec: Record<string, unknown> | null;
  const platforms = record(release.platforms);
  if (platforms) {
    spec = record(platforms[`${key}-${kind}`]) ?? record(platforms[key]);
    if (!spec) throw new Error(`the platform \`${key}\` was not found on the response \`platforms\` object`);
  } else {
    spec = release;
  }
  const url = text(spec.url);
  const signature = text(spec.minisign_signature) ?? text(spec.signature);
  if (!url) throw new Error('the `url` field was not found on the response');
  if (!signature) throw new Error('the `signature` field was not found on the response');
  const parsed = new URL(url);
  if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error(`unsupported update URL: ${url}`);
  if (compareVersions(version, currentVersion) <= 0) return null;
  return {
    version: version.replace(/^v/, ''),
    notes: typeof release.notes === 'string' ? release.notes : '',
    pubDate: text(release.pub_date),
    url: parsed.toString(),
    signature,
    sha256: text(spec.sha256),
    size: count(spec.size),
    runtime: runtimeEntry(spec.runtime),
    installer: installerEntry(spec.installer),
  };
}

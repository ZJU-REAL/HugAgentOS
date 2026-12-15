// Build-time brand constants.
//
// Every value is read as a literal `process.env.JX_*` member expression so that
// scripts/bundle-main.mjs can replace it at build time through esbuild `define`.
// Do not refactor into `process.env[key]`: a computed lookup is never replaced.
import type { Brand } from '../contracts/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { trimTrailingSlashes } from '../util/url.ts';

/** App identifier (names the data dirs). Brand builds override it through their config overlay. */
export const DEFAULT_APP_IDENTIFIER = 'com.hugagent.desktop';
/** Product name; JX_BRAND_NAME overrides it for branded builds. */
export const DEFAULT_BRAND_NAME = 'HugAgentOS';

/** Digits only, 1..=65535, otherwise the fallback. */
export function parseU16Or(value: string | undefined, fallback: number): number {
  const parsed = /^[0-9]+$/.test(value ?? '') ? Number(value) : 0;
  return parsed >= 1 && parsed <= 0xffff ? parsed : fallback;
}

/** Only an explicit `1` / `true` / `TRUE` / `yes` switches a build flag on. */
export function envFlag(value: string | undefined): boolean {
  return value === '1' || value === 'true' || value === 'TRUE' || value === 'yes';
}

export interface BrandOverrides {
  /** Electron `app.getVersion()` (package.json `version`). */
  appVersion?: string;
}

export function resolveBrand(overrides: BrandOverrides = {}): Brand {
  return {
    name: process.env.JX_BRAND_NAME ?? DEFAULT_BRAND_NAME,
    tagline: process.env.JX_BRAND_TAGLINE ?? sessionStrings.defaultTagline,
    defaultServerBase: process.env.JX_DEFAULT_SERVER_BASE ?? 'http://localhost:3000',
    desktopUpdateBase: process.env.JX_DESKTOP_UPDATE_BASE ?? '',
    localServiceName: process.env.JX_LOCAL_SERVICE_NAME ?? 'hugagent',
    loginLogoUrl: process.env.JX_BRAND_LOGO_URL ?? '/icon.png',
    websiteUrl: process.env.JX_BRAND_WEBSITE_URL ?? '',
    localServerPort: parseU16Or(process.env.JX_LOCAL_SERVER_PORT, 32101),
    localScriptRunnerPort: parseU16Or(process.env.JX_LOCAL_SCRIPT_RUNNER_PORT, 8900),
    localMcpPortOffset: parseU16Or(process.env.JX_LOCAL_MCP_PORT_OFFSET, 0),
    themeStorageKey: process.env.JX_THEME_STORAGE_KEY ?? 'hugagent_theme_mode',
    hybridOnly: envFlag(process.env.JX_DESKTOP_HYBRID_ONLY),
    appVersion: overrides.appVersion ?? (process.env.JX_APP_VERSION ?? '0.0.0'),
    // Names the per-user data directories (config/paths.ts).
    appIdentifier: process.env.JX_APP_IDENTIFIER ?? DEFAULT_APP_IDENTIFIER,
  };
}

/** The branded loopback address of the local backend. */
export function localServerBase(brand: Pick<Brand, 'localServerPort'>): string {
  return `http://127.0.0.1:${brand.localServerPort}`;
}

/** Trim whitespace and every trailing `/`. */
export function trimBase(value: string): string {
  return trimTrailingSlashes(value.trim());
}

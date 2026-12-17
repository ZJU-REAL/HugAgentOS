// Build-time brand constants.
//
// Every value is read as a literal `process.env.JX_*` member expression so that
// scripts/bundle-main.mjs can replace it at build time through esbuild `define`.
// Do not refactor into `process.env[key]`: a computed lookup is never replaced.
// scripts/build-desktop.mjs and electron-builder.config.cjs resolve the same brand, so the
// packaging (app id, URL scheme, signing key) always matches what the bundle was built with.
import type { Brand, ProvisionMode } from '../contracts/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import { isProvisionMode } from './provision-mode.ts';
import { PROVISION_MODES } from '../constants.ts';

/** App identifier (names the data dirs). Brand builds override it through their config overlay. */
export const DEFAULT_APP_IDENTIFIER = 'com.hugagent.desktop';
/** Product name; JX_BRAND_NAME overrides it for branded builds. */
export const DEFAULT_BRAND_NAME = 'HugAgentOS';
/** Updater public key trusted by every installed HugAgentOS client (key id 28228CD179B81766). */
export const DEFAULT_UPDATER_PUBLIC_KEY =
  'dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDI4MjI4Q0QxNzlCODE3NjYKUldSbUY3aDUwWXdpS0w2bW1tYzU4Tk4xUDJpRnRLdUhZVjc4ZXIyYzhoWUtHUjMzUkhnRS9RRkoK';
/** URL scheme registered by every installed HugAgentOS client. */
export const DEFAULT_PROTOCOL_SCHEME = 'hugagent';
/** Business data directory under home (macOS, Linux) of every installed HugAgentOS client. */
export const DEFAULT_DATA_DIR_NAME = '.hugagent';
/** Account-key prefix of the session entries of every installed HugAgentOS client. */
export const DEFAULT_CREDENTIAL_PREFIX = 'HugAgentOS';
/** macOS Keychain service of every installed HugAgentOS client. */
export const DEFAULT_KEYCHAIN_SERVICE = 'HugAgentOS Desktop';
/** Linux secret-tool service of every installed HugAgentOS client. */
export const DEFAULT_SECRET_SERVICE = 'HugAgentOS';
/** Linux package/executable base name of every installed HugAgentOS client (hugagent-desktop, hugagent-uos). */
export const DEFAULT_PACKAGE_NAME = 'hugagent';

/** Reverse-DNS app identifier; also written into the packaged Linux postrm script. */
export const APP_IDENTIFIER_PATTERN = /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/;
/** Keychain / Secret Service names: printable, no leading space. */
const SERVICE_NAME_PATTERN = /^[A-Za-z0-9._-][A-Za-z0-9._ -]*$/;

/** Digits only, 1..=65535, otherwise the fallback. */
export function parseU16Or(value: string | undefined, fallback: number): number {
  const parsed = /^[0-9]+$/.test(value ?? '') ? Number(value) : 0;
  return parsed >= 1 && parsed <= 0xffff ? parsed : fallback;
}

/** Only an explicit `1` / `true` / `TRUE` / `yes` switches a build flag on. */
export function envFlag(value: string | undefined): boolean {
  return value === '1' || value === 'true' || value === 'TRUE' || value === 'yes';
}

/** A build value that must match `pattern` when set; a bad value fails the build and the start. */
function checked(name: string, value: string | undefined, fallback: string, pattern: RegExp): string {
  if (value === undefined) return fallback;
  if (!pattern.test(value)) throw new Error(`${name} is invalid: ${JSON.stringify(value)}`);
  return value;
}

export interface BrandOverrides {
  /** Electron `app.getVersion()` (package.json `version`). */
  appVersion: string;
}

export function resolveBrand(overrides: BrandOverrides): Brand {
  const name = process.env.JX_BRAND_NAME ?? DEFAULT_BRAND_NAME;
  return {
    name,
    // The product title on shell pages; HugAgentOS's has always been "<name>OS".
    productName: process.env.JX_PRODUCT_NAME ?? (name.endsWith("OS") ? name : `${name}OS`),
    tagline: process.env.JX_BRAND_TAGLINE ?? sessionStrings.defaultTagline(name),
    // Development and test default; scripts/build-desktop.mjs refuses a release build without it.
    defaultServerBase: process.env.JX_DEFAULT_SERVER_BASE ?? 'http://localhost:3000',
    desktopUpdateBase: process.env.JX_DESKTOP_UPDATE_BASE ?? '',
    // The default brand draws its built-in mark; another brand shows its packaged icon unless it names a logo.
    loginLogoUrl: process.env.JX_BRAND_LOGO_URL ?? (name === DEFAULT_BRAND_NAME ? null : '/icon.png'),
    websiteUrl: process.env.JX_BRAND_WEBSITE_URL ?? '',
    localServerPort: parseU16Or(process.env.JX_LOCAL_SERVER_PORT, 32101),
    localScriptRunnerPort: parseU16Or(process.env.JX_LOCAL_SCRIPT_RUNNER_PORT, 8900),
    localMcpPortOffset: parseU16Or(process.env.JX_LOCAL_MCP_PORT_OFFSET, 0),
    themeStorageKey: process.env.JX_THEME_STORAGE_KEY ?? 'hugagent_theme_mode',
    hybridOnly: envFlag(process.env.JX_DESKTOP_HYBRID_ONLY),
    appVersion: overrides.appVersion,
    appIdentifier: checked('JX_APP_IDENTIFIER', process.env.JX_APP_IDENTIFIER, DEFAULT_APP_IDENTIFIER, APP_IDENTIFIER_PATTERN),
    updaterPublicKey: process.env.JX_UPDATER_PUBLIC_KEY ?? DEFAULT_UPDATER_PUBLIC_KEY,
    protocolScheme: checked('JX_PROTOCOL_SCHEME', process.env.JX_PROTOCOL_SCHEME, DEFAULT_PROTOCOL_SCHEME, /^[a-z][a-z0-9+.-]*$/),
    dataDirName: checked('JX_DATA_DIR_NAME', process.env.JX_DATA_DIR_NAME, DEFAULT_DATA_DIR_NAME, /^[A-Za-z0-9._-]+$/),
    credentialPrefix: checked('JX_CREDENTIAL_PREFIX', process.env.JX_CREDENTIAL_PREFIX, DEFAULT_CREDENTIAL_PREFIX, /^[A-Za-z0-9._ -]+$/),
    keychainService: checked('JX_KEYCHAIN_SERVICE', process.env.JX_KEYCHAIN_SERVICE, DEFAULT_KEYCHAIN_SERVICE, SERVICE_NAME_PATTERN),
    secretService: checked('JX_SECRET_SERVICE', process.env.JX_SECRET_SERVICE, DEFAULT_SECRET_SERVICE, SERVICE_NAME_PATTERN),
    // Debian package-name rules; also the executable and desktop-entry names.
    packageName: checked('JX_PACKAGE_NAME', process.env.JX_PACKAGE_NAME, DEFAULT_PACKAGE_NAME, /^[a-z0-9][a-z0-9+.-]+$/),
    defaultProvisionMode: parseProvisionMode(process.env.JX_DEFAULT_PROVISION_MODE),
  };
}

function parseProvisionMode(value: string | undefined): ProvisionMode {
  if (value === undefined) return 'local_only';
  if (!isProvisionMode(value)) {
    throw new Error(`JX_DEFAULT_PROVISION_MODE must be one of ${PROVISION_MODES.join(', ')}: ${JSON.stringify(value)}`);
  }
  return value;
}

/** The branded loopback address of the local backend. */
export function localServerBase(brand: Pick<Brand, 'localServerPort'>): string {
  return `http://127.0.0.1:${brand.localServerPort}`;
}

/** Trim whitespace and every trailing `/`. */
export function trimBase(value: string): string {
  return trimTrailingSlashes(value.trim());
}

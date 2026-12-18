// server.json + install-mode.pending.
// Resolution order: HUGAGENT_SERVER_BASE env > <configDir>/server.json > build-time default.
import fs from 'node:fs';
import path from 'node:path';
import type { AppConfig, Brand, ConfigStore, ConfigView, DeploymentMode, ProvisionMode } from '../contracts/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { atomicWriteJson } from '../util/fs.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import { localServerBase, trimBase } from './brand.ts';
import { isProvisionMode } from './provision-mode.ts';

type ConfigBrand = Pick<Brand, 'defaultServerBase' | 'desktopUpdateBase' | 'localServerPort' | 'defaultProvisionMode'>;

const DEPLOYMENT_MODES: readonly DeploymentMode[] = ['local', 'remote'];

export function defaultConfig(brand: ConfigBrand): AppConfig {
  return {
    deployment_mode: 'remote',
    provision_mode: null,
    cloud_server_base: '',
    server_base: brand.defaultServerBase,
    // Unknown until the server names it: the device login delivers the token with the server's cookie name.
    cookie_name: '',
    insecure_tls: false,
  };
}

/**
 * Missing fields take their default, unknown
 * fields are ignored, any present field of the wrong type fails the whole document (null).
 */
export function parseAppConfig(text: string, brand: ConfigBrand): AppConfig | null {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return null;
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null;
  const raw = value as Record<string, unknown>;
  const cfg = defaultConfig(brand);
  if ('deployment_mode' in raw) {
    if (!DEPLOYMENT_MODES.includes(raw.deployment_mode as DeploymentMode)) return null;
    cfg.deployment_mode = raw.deployment_mode as DeploymentMode;
  }
  if ('provision_mode' in raw && raw.provision_mode !== null) {
    if (!isProvisionMode(raw.provision_mode)) return null;
    cfg.provision_mode = raw.provision_mode;
  }
  for (const key of ['cloud_server_base', 'server_base', 'cookie_name'] as const) {
    if (key in raw) {
      if (typeof raw[key] !== 'string') return null;
      cfg[key] = raw[key];
    }
  }
  if ('insecure_tls' in raw) {
    if (typeof raw.insecure_tls !== 'boolean') return null;
    cfg.insecure_tls = raw.insecure_tls;
  }
  return cfg;
}

export function provisionModeOf(cfg: AppConfig): ProvisionMode {
  return cfg.provision_mode ?? (cfg.deployment_mode === 'local' ? 'local_only' : 'cloud_only');
}

/** ConfigView accessors over one in-memory AppConfig. */
export function createConfigView(raw: AppConfig, brand: ConfigBrand, env: NodeJS.ProcessEnv = process.env): ConfigView {
  const serverBaseTrimmed = () => trimTrailingSlashes(raw.server_base);
  const usesLocalServer = () => raw.deployment_mode === 'local';
  return {
    raw,
    serverBaseTrimmed,
    usesLocalServer,
    provisionMode: () => provisionModeOf(raw),
    cloudBase() {
      const remembered = trimBase(raw.cloud_server_base);
      if (remembered) return remembered;
      if (raw.deployment_mode === 'remote') {
        const base = serverBaseTrimmed();
        if (base) return base;
      }
      return trimBase(brand.defaultServerBase);
    },
    updateBase() {
      const override = env.HUGAGENT_UPDATE_SERVER_BASE;
      if (override !== undefined && trimBase(override)) return trimBase(override);
      if (usesLocalServer()) {
        const configured = trimBase(brand.desktopUpdateBase);
        if (configured) return configured;
        return trimBase(brand.defaultServerBase);
      }
      return serverBaseTrimmed();
    },
  };
}

export function createConfigStore(
  paths: { configDir: string },
  brand: ConfigBrand,
  env: NodeJS.ProcessEnv = process.env,
): ConfigStore {
  const configDir = paths.configDir;
  const serverJson = path.join(configDir, 'server.json');
  const pendingFile = path.join(configDir, 'install-mode.pending');
  const envServerBase = () => {
    const v = env.HUGAGENT_SERVER_BASE;
    return v !== undefined && v.trim() ? v : null;
  };

  function loadRaw(): AppConfig {
    let cfg = defaultConfig(brand);
    let text: string | null = null;
    try {
      text = fs.readFileSync(serverJson, 'utf8');
    } catch {
      text = null;
    }
    if (text !== null) {
      const parsed = parseAppConfig(text, brand);
      if (parsed) cfg = parsed;
      else console.error(sessionStrings.configParseFailed);
    }
    const forced = envServerBase();
    if (forced !== null) {
      cfg.server_base = forced;
      cfg.deployment_mode = 'remote';
    }
    // The local backend port comes from the brand namespace; correct stale ports in memory only.
    if (cfg.deployment_mode === 'local') cfg.server_base = localServerBase(brand);
    // Dual is always cloud-primary. Files written before that rule say `local` and were never
    // rewritten, so the correction stays.
    if (provisionModeOf(cfg) === 'dual' && cfg.deployment_mode === 'local') {
      const cloud = createConfigView(cfg, brand, env).cloudBase();
      if (cloud.trim()) {
        cfg.deployment_mode = 'remote';
        cfg.server_base = cloud;
      }
    }
    return cfg;
  }

  function save(cfg: AppConfig): void {
    try {
      atomicWriteJson(serverJson, cfg);
    } catch (error) {
      throw new Error(sessionStrings.configWriteFailed(errorText(error)));
    }
  }

  function hasServerJson(): boolean {
    try {
      return fs.statSync(serverJson).isFile();
    } catch {
      return false;
    }
  }

  return {
    isProvisioned() {
      if (envServerBase() !== null) return true;
      if (!hasServerJson()) return false;
      const cfg = loadRaw();
      if (cfg.provision_mode === null) return false;
      if (cfg.provision_mode === 'local_only') return true;
      return cfg.cloud_server_base.trim() !== '';
    },
    load: () => createConfigView(loadRaw(), brand, env),
    firstRunProvisionMode(localSupported) {
      // An earlier install or the silent installer's preselection already chose.
      if (hasServerJson()) return provisionModeOf(loadRaw());
      const mode = brand.defaultProvisionMode;
      return mode === 'cloud_only' || localSupported ? mode : 'cloud_only';
    },
    saveCookieName(name) {
      const cfg = loadRaw();
      cfg.cookie_name = name;
      save(cfg);
    },
    saveServerBase(serverBase) {
      const cfg = loadRaw();
      cfg.deployment_mode = 'remote';
      const base = trimBase(serverBase);
      cfg.cloud_server_base = base;
      cfg.server_base = base;
      save(cfg);
    },
    provision(mode, localBase, cloudBase) {
      const cfg = loadRaw();
      const cloud = trimBase(cloudBase);
      if (cloud) cfg.cloud_server_base = cloud;
      if (mode === 'local_only') {
        cfg.deployment_mode = 'local';
        cfg.server_base = trimBase(localBase);
      } else {
        // cloud_only and dual both land on the cloud identity (dual = cloud-primary).
        cfg.deployment_mode = 'remote';
        cfg.server_base = cfg.cloud_server_base;
      }
      cfg.provision_mode = mode;
      save(cfg);
    },
    pendingInstallerMode() {
      let value: string;
      try {
        value = fs.readFileSync(pendingFile, 'utf8');
      } catch {
        return null;
      }
      switch (value.trim().toLowerCase()) {
        case 'local':
          return 'local_only';
        case 'remote':
          return 'cloud_only';
        default:
          return null;
      }
    },
    preselectProvisionMode(mode) {
      const cfg = loadRaw();
      cfg.provision_mode = mode;
      // Only cloud modes are preselected: a server.json of an earlier local install must not keep
      // the session on the local server.
      cfg.deployment_mode = 'remote';
      cfg.server_base = trimBase(cfg.cloud_server_base) || brand.defaultServerBase;
      save(cfg);
    },
    clearPendingInstallerMode() {
      try {
        fs.unlinkSync(pendingFile);
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') return;
        throw new Error(sessionStrings.pendingInstallerClearFailed(errorText(error)));
      }
    },
    applyFixedDualMode(view) {
      const cloud = trimBase(brand.defaultServerBase);
      const cfg: AppConfig = {
        ...view.raw,
        cloud_server_base: cloud,
        server_base: cloud,
        deployment_mode: 'remote',
        provision_mode: 'dual',
      };
      return createConfigView(cfg, brand, env);
    },
  };
}

// Contract: configuration, brand and filesystem layout.

export type DeploymentMode = 'local' | 'remote';
export type ProvisionMode = 'local_only' | 'cloud_only' | 'dual';

/** Build-time brand constants. Injected by esbuild `define` from JX_* env vars. */
export interface Brand {
  name: string; // JX_BRAND_NAME, default "HugAgentOS"
  tagline: string; // JX_BRAND_TAGLINE
  defaultServerBase: string; // JX_DEFAULT_SERVER_BASE
  desktopUpdateBase: string; // JX_DESKTOP_UPDATE_BASE
  localServiceName: string; // JX_LOCAL_SERVICE_NAME
  loginLogoUrl: string; // JX_BRAND_LOGO_URL
  websiteUrl: string; // JX_BRAND_WEBSITE_URL
  localServerPort: number; // JX_LOCAL_SERVER_PORT, default 32101
  localScriptRunnerPort: number;
  localMcpPortOffset: number;
  themeStorageKey: string;
  hybridOnly: boolean; // JX_DESKTOP_HYBRID_ONLY
  appVersion: string;
  /** JX_APP_IDENTIFIER, default "com.hugagent.desktop" (names the data dirs). */
  appIdentifier?: string;
}

/** server.json, JSON shape and snake_case keys of every installed client. */
export interface AppConfig {
  deployment_mode: DeploymentMode;
  provision_mode: ProvisionMode | null;
  cloud_server_base: string;
  server_base: string;
  cookie_name: string;
  insecure_tls: boolean;
}

/** Derived accessors. */
export interface ConfigView {
  readonly raw: AppConfig;
  serverBaseTrimmed(): string;
  usesLocalServer(): boolean;
  provisionMode(): ProvisionMode;
  cloudBase(): string;
  updateBase(): string;
}

export interface ConfigStore {
  isProvisioned(): boolean;
  load(): ConfigView;
  saveServerBase(serverBase: string): void;
  provision(mode: ProvisionMode, localBase: string, cloudBase: string): void;
  /** The silent installer's one-shot choice (/HUGAGENT_LOCAL, /HUGAGENT_REMOTE). */
  pendingInstallerMode(): 'local_only' | 'cloud_only' | null;
  /** Remember a cloud mode whose server address is still to be entered. */
  preselectProvisionMode(mode: 'cloud_only' | 'dual'): void;
  clearPendingInstallerMode(): void;
  applyFixedDualMode(cfg: ConfigView): ConfigView;
}

export interface Prefs {
  loadCloseAction(): 'minimize' | 'exit' | null;
  saveCloseAction(action: 'minimize' | 'exit' | null): void;
  /** The saved zoom factor, unchecked (windows/zoom-steps.ts sanitizeZoom). */
  loadUiZoom(): number | null;
  saveUiZoom(zoom: number): void;
}

/** Absolute paths (see config/paths.ts). */
export interface AppPaths {
  configDir: string; // <config root>/<identifier>
  localDataDir: string; // <local data root>/<identifier>
  cacheDir: string; // <cache root>/<identifier> (updates live in cacheDir/updates)
  localServerRoot: string; // localDataDir/local-server
  localServerDataDir: string; // business data
  capsRoot: string; // HUGAGENT_CAPS_ROOT
  resourceDir: string; // packaged resources (server-ce.zip, runtime-core.tar.gz, web/, shared/)
  webDir: string; // built frontend dist
  sharedDir: string; // desktop/shared (chrome/, pages/, update-progress.html)
  homeDir: string;
  electronUserData: string; // configDir/electron (Chromium profile)
}

// Contract: configuration, brand and filesystem layout.

export type DeploymentMode = 'local' | 'remote';
export type ProvisionMode = 'local_only' | 'cloud_only' | 'dual';

/** Build-time brand constants. Injected by esbuild `define` from JX_* env vars (config/brand.ts). */
export interface Brand {
  name: string; // JX_BRAND_NAME, default "HugAgentOS"
  productName: string; // JX_PRODUCT_NAME, default "<name>OS"
  tagline: string; // JX_BRAND_TAGLINE, default derived from the name (strings/session.ts)
  defaultServerBase: string; // JX_DEFAULT_SERVER_BASE (release builds must set it)
  desktopUpdateBase: string; // JX_DESKTOP_UPDATE_BASE
  /** JX_BRAND_LOGO_URL; null = the built-in HugAgentOS mark (default brand without a logo URL). */
  loginLogoUrl: string | null;
  /** JX_BRAND_WEBSITE_URL; empty hides the "visit website" menu item. */
  websiteUrl: string;
  localServerPort: number; // JX_LOCAL_SERVER_PORT, default 32101
  localScriptRunnerPort: number;
  localMcpPortOffset: number;
  themeStorageKey: string;
  hybridOnly: boolean; // JX_DESKTOP_HYBRID_ONLY
  appVersion: string;
  /** JX_APP_IDENTIFIER, default "com.hugagent.desktop" (names the data dirs, the installer's app id). */
  appIdentifier: string;
  /** JX_UPDATER_PUBLIC_KEY: base64 minisign public key file every update package must be signed for. */
  updaterPublicKey: string;
  /** JX_PROTOCOL_SCHEME, default "hugagent": the URL scheme that focuses the running app. */
  protocolScheme: string;
  /** JX_DATA_DIR_NAME, default ".hugagent": business data under the home directory (macOS, Linux). */
  dataDirName: string;
  /** JX_CREDENTIAL_PREFIX, default "HugAgentOS": account-key prefix of the session entries in the system credential store. */
  credentialPrefix: string;
  /** JX_KEYCHAIN_SERVICE, default "HugAgentOS Desktop": macOS Keychain service of the session entries. */
  keychainService: string;
  /** JX_SECRET_SERVICE, default "HugAgentOS": Linux Secret Service (secret-tool) `service` attribute of the session entries. */
  secretService: string;
  /** JX_PACKAGE_NAME, default "hugagent": Linux package and executable base name (`<name>-desktop`, UOS `<name>-uos`). */
  packageName: string;
  /** JX_DEFAULT_PROVISION_MODE, default "local_only": preselected on the first-run run-mode page. */
  defaultProvisionMode: ProvisionMode;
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
  /** The session cookie name the server delivered with its token. */
  saveCookieName(name: string): void;
  provision(mode: ProvisionMode, localBase: string, cloudBase: string): void;
  /**
   * Run mode preselected on the first-run page: what server.json already says, otherwise the brand
   * default; a mode that needs the local server falls back to cloud_only where it is unsupported.
   */
  firstRunProvisionMode(localSupported: boolean): ProvisionMode;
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
  /** Writes are batched; resolves once every saved value is on disk (called on exit). */
  flush(): Promise<void>;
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

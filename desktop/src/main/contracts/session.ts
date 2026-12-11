// Contract: session state, credentials, device login, hybrid bridge.

export interface SessionEpoch {
  current(): number;
  bump(): number;
  /** True while the current epoch's account is active (not mid-switch). */
  isActive(): boolean;
  /** Wakes on every bump/activate. */
  subscribe(listener: () => void): () => void;
}

/** Hybrid bridge readiness, serialized with these snake_case keys to the setup page. */
export interface BridgeSync {
  identity_ready: boolean;
  capabilities_ready: boolean;
  models_ready: boolean;
  error: string | null;
  retrying: boolean;
}

export interface SessionSnapshot {
  token: string | null;
  bridgeUser: string | null;
  /** Hybrid bridge readiness. */
  bridge: BridgeSync;
}

export interface SessionState {
  readonly epoch: SessionEpoch;
  restoring: boolean;
  snapshot(): SessionSnapshot;
  token(): string | null;
  hasToken(): boolean;
  isCurrent(expectedEpoch: number, token: string): boolean;
  accept(expectedEpoch: number, token: string): boolean;
  clear(expectedEpoch: number): string | null;
  /** Fires after every accept/clear. */
  onChange(listener: () => void): () => void;
}

/** OS credential store. Entry keys are unchanged from earlier releases so logins survive upgrades. */
export interface CredentialStore {
  read(key: string): string | null;
  write(key: string, token: string): void;
  delete(key: string): void;
}

export interface TokenStore {
  /** Honours the auth-cleared tombstone and migrates legacy auth.json. */
  load(serverBase: string): string | null;
  save(serverBase: string, token: string): void;
  clear(serverBase: string): void;
}

/** Login card view, served as JSON by GET /__desktop/login/status. */
export interface DeviceLoginView {
  status: string;
  message: string;
  confirm_code: string;
}

export interface DeviceLogin {
  /** Current login card state for /__desktop/login/status. */
  view(): DeviceLoginView;
}

export interface HybridBridge {
  /** Start the cloud→local bridge; re-pushes when local server ready_generation changes. */
  onCloudLogin(epoch: number): void;
  onLogout(): void;
  readonly bridgeSecret: string;
  readonly deviceId: string;
}

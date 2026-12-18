// Contract: session state, credentials, device login, hybrid bridge.

export interface SessionEpoch {
  current(): number;
  /** True while the current epoch's account is active (not mid-switch). */
  isActive(): boolean;
  /** Wakes on every advance/activate. */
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

/** OS credential store. Entry keys must not change, or every user is logged out. */
export interface CredentialStore {
  read(key: string): string | null;
  write(key: string, token: string): void;
  delete(key: string): void;
}

export interface TokenStore {
  /** null after a logout (auth-cleared tombstone) or when nothing is stored. */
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

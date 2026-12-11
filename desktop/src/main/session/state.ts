// Owns the in-memory account and bridge state. Callers never get write access.
import type { BridgeSync, SessionSnapshot, SessionState } from '../contracts/index.ts';
import { Epoch } from './epoch.ts';

export function emptyBridgeSync(): BridgeSync {
  return { identity_ready: false, capabilities_ready: false, models_ready: false, error: null, retrying: false };
}

export interface DesktopSnapshot extends SessionSnapshot {
  bridge: BridgeSync;
}

export interface DesktopSessionState extends SessionState {
  readonly epoch: Epoch;
  snapshot(): DesktopSnapshot;
  setBridgeUser(expected: number, user: string): boolean;
  updateBridge(expected: number, change: (sync: BridgeSync) => void): boolean;
  /** Wake onChange listeners without a state change (local-server notifyChanged callers). */
  notifyChanged(): void;
}

export function createSessionState(token: string | null): DesktopSessionState {
  const epoch = new Epoch();
  const listeners = new Set<() => void>();
  let state: DesktopSnapshot = { token, bridgeUser: null, bridge: emptyBridgeSync() };
  let restoring = false;
  const notify = () => {
    for (const listener of [...listeners]) {
      try {
        listener();
      } catch (error) {
        console.error('[session] listener failed', error);
      }
    }
  };
  const live = (expected: number) => epoch.matches(expected) && epoch.isActive();

  return {
    epoch,
    get restoring() {
      return restoring;
    },
    set restoring(value: boolean) {
      if (restoring === value) return;
      restoring = value;
      notify();
    },
    snapshot: () => ({ token: state.token, bridgeUser: state.bridgeUser, bridge: { ...state.bridge } }),
    token: () => state.token,
    hasToken: () => state.token !== null,
    isCurrent: (expected, value) => live(expected) && state.token === value,
    accept(expected, value) {
      if (!epoch.matches(expected)) return false;
      state.token = value;
      notify();
      return true;
    },
    clear(expected) {
      if (!epoch.matches(expected)) return null;
      // Token, bridge user and bridge readiness all reset together.
      const old = state.token;
      state = { token: null, bridgeUser: null, bridge: emptyBridgeSync() };
      notify();
      return old;
    },
    setBridgeUser(expected, user) {
      if (!live(expected)) return false;
      state.bridgeUser = user;
      notify();
      return true;
    },
    updateBridge(expected, change) {
      if (!live(expected)) return false;
      change(state.bridge);
      notify();
      return true;
    },
    onChange(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    notifyChanged: notify,
  };
}

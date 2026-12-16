// Hybrid (dual mode) shell glue.
import type { ConfigView, LocalServerManager } from '../contracts/index.ts';
import type { HttpClient } from '../net/index.ts';
import type { DesktopSessionState, SessionHybridHooks } from '../session/index.ts';
import { runCloudLogin, type BridgeTimings } from './bridge.ts';
import { clearCloudBridge } from './identity.ts';
import type { BridgeContext } from './sync.ts';

export { loadOrCreateBridgeSecret, loadOrCreateDeviceId, fetchCloudUser, bridgeUserJson } from './identity.ts';
export { modelImportPayload, fetchModelPayload } from './models.ts';
export { syncDesktopRuntimeOnce } from './sync.ts';
export type { BridgeContext } from './sync.ts';
export {
  runCloudLogin,
  waitRenewalOrRestart,
  watchStatus,
  readinessPollDelayMs,
  renewalDelaySecs,
  renewalFailed,
  READINESS_POLL_BASE_MS,
  READINESS_POLL_MAX_MS,
} from './bridge.ts';

export interface HybridDeps {
  config: ConfigView;
  session: DesktopSessionState;
  localServer: LocalServerManager;
  bridgeSecret: string;
  deviceId: string;
  /** Shared HTTP client (net/createHttpClient with the config's insecure_tls). */
  http: HttpClient;
  timings?: BridgeTimings;
}


/** Only constructed when provision mode is dual. */
export function createHybridBridge(deps: HybridDeps): SessionHybridHooks {
  const context: BridgeContext = {
    http: deps.http,
    cloudBase: deps.config.serverBaseTrimmed(),
    get cookieName() {
      return deps.config.raw.cookie_name;
    },
    session: deps.session,
    bridgeSecret: deps.bridgeSecret,
    deviceId: deps.deviceId,
    localBase: deps.localServer.serverBase,
    notifyChanged: () => deps.localServer.notifyChanged(),
  };
  return {
    onCloudLogin(epoch) {
      void runCloudLogin(context, deps.localServer, epoch, deps.timings).catch((error: unknown) => {
        console.error('[hybrid]', error);
      });
    },
    clearCloudBridge: () => clearCloudBridge(deps.http, context.localBase, deps.bridgeSecret),
  };
}

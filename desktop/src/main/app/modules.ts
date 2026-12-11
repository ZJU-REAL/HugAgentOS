// The service modules bootstrap assembles. Injected so test/electron can boot the shell
// with fakes while the real implementations are developed in parallel.
import * as config from '../config/index.ts';
import * as hybrid from '../hybrid/index.ts';
import * as net from '../net/index.ts';
import * as localServer from '../local-server/index.ts';
import * as payload from '../payload/index.ts';
import * as proxy from '../proxy/index.ts';
import * as session from '../session/index.ts';
import * as update from '../update/index.ts';

export interface ShellModules {
  resolveBrand: typeof config.resolveBrand;
  resolvePaths: typeof config.resolvePaths;
  createConfigStore: typeof config.createConfigStore;
  createPrefs: typeof config.createPrefs;
  currentTarget: typeof payload.currentTarget;
  createLocalServerManager: typeof localServer.createLocalServerManager;
  loadOrCreateBridgeSecret: typeof hybrid.loadOrCreateBridgeSecret;
  loadOrCreateDeviceId: typeof hybrid.loadOrCreateDeviceId;
  createHybridBridge: typeof hybrid.createHybridBridge;
  createSessionState: typeof session.createSessionState;
  createTokenStore: typeof session.createTokenStore;
  createDeviceLogin: typeof session.createDeviceLogin;
  createSessionFlows: typeof session.createSessionFlows;
  startProxy: typeof proxy.startProxy;
  createUpdateService: typeof update.createUpdateService;
  createHttpClient: typeof net.createHttpClient;
  updateStatus: typeof update.updateStatus;
  subscribeUpdateStatus: typeof update.subscribeUpdateStatus;
}

export const realModules: ShellModules = {
  resolveBrand: config.resolveBrand,
  resolvePaths: config.resolvePaths,
  createConfigStore: config.createConfigStore,
  createPrefs: config.createPrefs,
  currentTarget: payload.currentTarget,
  createLocalServerManager: localServer.createLocalServerManager,
  loadOrCreateBridgeSecret: hybrid.loadOrCreateBridgeSecret,
  loadOrCreateDeviceId: hybrid.loadOrCreateDeviceId,
  createHybridBridge: hybrid.createHybridBridge,
  createSessionState: session.createSessionState,
  createTokenStore: session.createTokenStore,
  createDeviceLogin: session.createDeviceLogin,
  createSessionFlows: session.createSessionFlows,
  startProxy: proxy.startProxy,
  createUpdateService: update.createUpdateService,
  updateStatus: update.updateStatus,
  subscribeUpdateStatus: update.subscribeUpdateStatus,
  createHttpClient: net.createHttpClient,
};

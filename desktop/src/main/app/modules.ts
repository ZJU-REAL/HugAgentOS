// The service modules bootstrap assembles, injected so test/electron can boot the shell with fakes.
import * as config from '../config/index.ts';
import * as hybrid from '../hybrid/index.ts';
import * as net from '../net/index.ts';
import * as localServer from '../local-server/index.ts';
import * as proxy from '../proxy/index.ts';
import * as session from '../session/index.ts';
import * as update from '../update/index.ts';

export const realModules = {
  resolveBrand: config.resolveBrand,
  resolvePaths: config.resolvePaths,
  createConfigStore: config.createConfigStore,
  createPrefs: config.createPrefs,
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

export type ShellModules = typeof realModules;

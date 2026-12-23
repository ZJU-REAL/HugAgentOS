// The shell's modules for tests: real paths, config, prefs, session state and proxy under HUGAGENT_TEST_ROOT;
// the local server, sign-in flows, updates, credentials and network are fakes that only record calls.
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import type { BrowserHostEndpoints, LocalServerManager, UpdateStatus } from '../../../src/main/contracts/index.ts';
import { realModules, type ShellModules } from '../../../src/main/app/modules.ts';
import type { HttpClient } from '../../../src/main/net/index.ts';
import type { DesktopSessionState, SessionFlows, SessionHybridHooks } from '../../../src/main/session/index.ts';
import { testBrand } from '../../unit/_helpers.ts';

export const state = {
  calls: [] as { name: string; args: unknown[] }[],
  updateStarted: false,
  browserHost: null as BrowserHostEndpoints | null,
  session: null as DesktopSessionState | null,
  record(name: string, ...args: unknown[]): void { this.calls.push({ name, args }); },
};

const root = process.env.HUGAGENT_TEST_ROOT ?? path.join(process.cwd(), '.electron-test');
const desktopDir = path.resolve(__dirname, '..', '..', '..', '..');
const CLOUD = 'https://cloud.example.test';

const brand = testBrand({
  defaultServerBase: CLOUD, appIdentifier: 'com.hugagent.desktop.test', protocolScheme: 'hugagent-test', dataDirName: '.hugagent-test',
  credentialPrefix: 'HugAgentOS-test', keychainService: 'HugAgentOS Desktop test', secretService: 'HugAgentOS-test', packageName: 'hugagent-test',
});

const localServer = {
  serverBase: 'http://127.0.0.1:32101',
  needsInstall: () => false,
  installInBackground: () => state.record('localServer.install'),
  startInBackground: () => state.record('localServer.start'),
  prepareInBackground: () => true,
  stop: async () => {},
  isReady: async () => true,
  reportedReady: () => true,
  snapshot: () => ({ phase: 'ready', progress: 100, message: '', logs: [], installed: true, ready: true, supported: true, server_base: 'http://127.0.0.1:32101' }),
  readyGeneration: () => 1,
  subscribe: () => () => {},
  notifyChanged: () => {},
  setBridgeSecret: () => {},
  setBrowserHost: (host) => { state.browserHost = host; },
  setRuntimeSources: () => {},
} satisfies LocalServerManager;

export const fakeModules = {
  ...realModules,
  resolveBrand: () => brand,
  resolvePaths: (input, os) => {
    const paths = realModules.resolvePaths({ ...input, profileRoot: root }, os);
    const webDir = path.join(root, 'web');
    mkdirSync(webDir, { recursive: true });
    writeFileSync(path.join(webDir, 'index.html'), '<!doctype html><html data-desktop-titlebar><body><h1 id="ready">Shell test page</h1></body></html>');
    return { ...paths, webDir, sharedDir: path.join(desktopDir, 'shared') };
  },
  createConfigStore: (paths, appBrand) => {
    const file = path.join(paths.configDir, 'server.json');
    if (process.env.HUGAGENT_TEST_PROVISIONED !== '0' && !existsSync(file)) {
      writeFileSync(file, JSON.stringify({ deployment_mode: 'remote', provision_mode: 'cloud_only', cloud_server_base: CLOUD, server_base: CLOUD, cookie_name: 'sid' }));
    }
    return {
      ...realModules.createConfigStore(paths, appBrand),
      saveServerBase: (base) => state.record('config.saveServerBase', base),
      provision: (...args) => state.record('config.provision', ...args),
    };
  },
  createLocalServerManager: () => localServer,
  loadOrCreateBridgeSecret: () => 'secret',
  loadOrCreateDeviceId: () => 'device',
  createHybridBridge: () => ({ onCloudLogin: () => {}, clearCloudBridge: async () => {} } satisfies SessionHybridHooks),
  createHttpClient: () => ({
    request: async () => { throw new Error('no network in shell tests'); },
    agentFor: () => new http.Agent(),
    destroy: () => {},
  } satisfies HttpClient),
  createSessionState: (token) => (state.session = realModules.createSessionState(token)),
  createTokenStore: () => ({ load: () => 'test-token', save: () => {}, clear: () => {} }),
  createSessionFlows: () => ({
    startupProbe: () => state.record('flows.startupProbe'),
    localSessionRestore: () => state.record('flows.localSessionRestore'),
    handleDeepLink: () => {},
    logout: async () => state.record('flows.logout'),
    startDeviceLogin: () => state.record('flows.startDeviceLogin'),
    cancelDeviceLogin: async () => state.record('flows.cancelDeviceLogin'),
  } satisfies SessionFlows),
  createUpdateService: () => ({ start: () => { state.updateStarted = true; }, checkInteractive: async () => {}, stop: () => {} }),
  updateStatus: (): UpdateStatus => ({ current_version: brand.appVersion, available_version: null, busy: false }),
  subscribeUpdateStatus: () => () => {},
} satisfies ShellModules;

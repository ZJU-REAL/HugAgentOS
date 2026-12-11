// Fake service modules so the UI shell boots on its own in tests. Everything lives under HUGAGENT_TEST_ROOT; a tiny loopback HTTP
// server stands in for proxy/ and serves the real shared shell pages + injected chrome.
import { mkdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import type {
  AppConfig, AppPaths, Brand, ConfigStore, ConfigView, LocalServerManager, Prefs, ProvisionMode, ProxyDeps, ProxyHandle, UpdateStatus,
} from '../../../src/main/contracts/index.ts';
import type { ShellModules } from '../../../src/main/app/modules.ts';
import type { DesktopHybridBridge } from '../../../src/main/hybrid/index.ts';
import type { HttpClient } from '../../../src/main/net/index.ts';
import { loadChromeAssets, platformTitlebarBlock } from '../../../src/main/proxy/chrome.ts';
import {
  createDeviceLogin, emptyBridgeSync, Epoch, type DesktopSessionState, type SessionFlows,
} from '../../../src/main/session/index.ts';

export interface TestState {
  calls: { name: string; args: unknown[] }[];
  token: string | null;
  provisioned: boolean;
  proxyDeps: ProxyDeps | null;
  updateStarted: boolean;
  record(name: string, ...args: unknown[]): void;
}

export const state: TestState = {
  calls: [],
  token: process.env.HUGAGENT_TEST_TOKEN ?? 'test-token',
  provisioned: process.env.HUGAGENT_TEST_PROVISIONED !== '0',
  proxyDeps: null,
  updateStarted: false,
  record(name, ...args) { this.calls.push({ name, args }); },
};

const root = process.env.HUGAGENT_TEST_ROOT ?? path.join(process.cwd(), '.electron-test');
const desktopDir = path.resolve(__dirname, '..', '..', '..', '..');

function readJson<T>(file: string, fallback: T): T {
  try { return JSON.parse(readFileSync(file, 'utf8')) as T; } catch { return fallback; }
}

function view(raw: AppConfig): ConfigView {
  return {
    raw,
    serverBaseTrimmed: () => raw.server_base.replace(/\/+$/, ''),
    usesLocalServer: () => raw.deployment_mode === 'local',
    provisionMode: () => raw.provision_mode ?? 'cloud_only',
    cloudBase: () => raw.cloud_server_base,
    updateBase: () => raw.server_base,
  };
}

const brand: Brand = {
  name: 'HugAgentOS', tagline: '', defaultServerBase: 'https://cloud.example.test', desktopUpdateBase: '',
  localServiceName: 'local', loginLogoUrl: '/icon.png', websiteUrl: 'https://example.test/', localServerPort: 32101,
  localScriptRunnerPort: 32102, localMcpPortOffset: 100, themeStorageKey: 'jx_theme', hybridOnly: false, appVersion: '1.0.5',
};

function page(file: string, deps: ProxyDeps, spa = false): string {
  const shellCss = readFileSync(path.join(deps.paths.sharedDir, 'pages', 'shell-css.html'), 'utf8');
  const html = readFileSync(path.join(deps.paths.sharedDir, 'pages', file), 'utf8')
    .replaceAll('__SHELL_CSS__', shellCss)
    .replaceAll('__BRAND_MARK__', '<span class="logo" aria-hidden="true"></span>')
    .replaceAll('__PLATFORM__', deps.platformName);
  return injectChrome(html, deps, spa);
}

function injectChrome(html: string, deps: ProxyDeps, spa: boolean): string {
  const block = platformTitlebarBlock(loadChromeAssets(deps.paths.sharedDir), deps.chromeVariant, spa, false);
  return html.replace(/<body([^>]*)>/i, (m) => `${m}${block}`);
}

// Current SPAs draw their own title row and mark <html data-desktop-titlebar>.
const SPA = `<!doctype html><html lang="zh-CN" data-desktop-titlebar><head><meta charset="utf-8"><title>HugAgentOS SPA</title>
<style>body{margin:0;font:14px -apple-system,"Segoe UI",sans-serif;background:#f6f7f9;color:#1f2329}
.jx-chatTopbar{height:40px;display:flex;align-items:center;gap:8px;padding:0 12px 0 88px;border-bottom:1px solid #e5e6eb;background:#fff}
.jx-chatTopbar button{height:28px}
main{padding:24px}</style></head><body>
<div class="jx-chatTopbar" id="topbar"><strong id="title">新对话</strong><button id="topbar-button" type="button">分享</button></div>
<main><h1 id="ready">Shell test page</h1><p id="zoom"></p><a id="external" href="https://example.com/">external</a>
<input id="field" value="hello"></main>
<script>document.getElementById('topbar-button').addEventListener('click',function(){document.body.dataset.clicked='1';});</script>
</body></html>`;

function startFakeProxy(deps: ProxyDeps) {
  state.proxyDeps = deps;
  const server = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const send = (body: string, type = 'text/html; charset=utf-8', status = 200) => {
      res.writeHead(status, { 'content-type': type, 'cache-control': 'no-store' });
      res.end(body);
    };
    const zoom = /^\/__desktop\/zoom\/(zoom_in|zoom_out|zoom_reset)$/.exec(url.pathname);
    if (zoom && req.method === 'POST') {
      deps.shell.dispatchAction(zoom[1]!);
      return send('', 'text/plain', 204);
    }
    switch (url.pathname) {
      case '/__desktop/login': return send(page('login-html.html', deps));
      case '/__desktop/close-confirm': return send(page('close-confirm-html.html', deps));
      case '/__desktop/update-progress': return send(readFileSync(path.join(deps.paths.sharedDir, 'update-progress.html'), 'utf8'));
      case '/__desktop/setup':
      case '/__desktop/init':
      case '/__desktop/server-config':
        return send(injectChrome(`<!doctype html><html><head><meta charset="utf-8"><title>shell</title></head><body><h1 id="ready">${url.pathname}</h1></body></html>`, deps, false));
      case '/login':
        return send('<!doctype html><html><body><h1 id="ready">login landing</h1></body></html>');
      default:
        return send(injectChrome(SPA, deps, true));
    }
  });
  return new Promise<ProxyHandle>((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const port = (server.address() as { port: number }).port;
      resolve({
        port,
        origin: `http://127.0.0.1:${port}`,
        close: () => new Promise<void>((done) => server.close(() => done())),
        emit: () => {},
      });
    });
  });
}

const localServer = {
  serverBase: 'http://127.0.0.1:32101',
  isInstalled: () => true,
  needsInstall: () => false,
  installInBackground: () => state.record('localServer.install'),
  startInBackground: () => state.record('localServer.start'),
  prepareInBackground: () => {
    if (localServer.needsInstall()) localServer.installInBackground();
    else localServer.startInBackground();
    return true;
  },
  stop: async () => { state.record('localServer.stop'); },
  isReady: async () => true,
  reportedReady: () => true,
  snapshot: () => ({ phase: 'ready', progress: 100, message: '', logs: [], installed: true, ready: true, supported: true, server_base: 'http://127.0.0.1:32101' }),
  readyGeneration: () => 1,
  subscribe: () => () => {},
  notifyChanged: () => {},
  setBridgeSecret: () => {},
  setRuntimeSources: (bases: string[]) => state.record('localServer.setRuntimeSources', bases),
} satisfies LocalServerManager;

function sessionState(): DesktopSessionState {
  const epoch = new Epoch();
  return {
    epoch,
    restoring: false,
    snapshot: () => ({ token: state.token, bridgeUser: null, bridge: emptyBridgeSync() }),
    token: () => state.token,
    hasToken: () => state.token !== null,
    isCurrent: (e, t) => epoch.matches(e) && t === state.token,
    accept: (_e, t) => { state.token = t; return true; },
    clear: () => { const old = state.token; state.token = null; return old; },
    onChange: () => () => {},
    setBridgeUser: () => true,
    updateBridge: () => true,
    notifyChanged: () => {},
  } satisfies DesktopSessionState;
}

const updateStatus = (): UpdateStatus => ({ current_version: brand.appVersion, available_version: null, busy: false });

/** The shell never reaches the network with the fakes. */
const httpClient = {
  insecureTls: false,
  request: async () => { throw new Error('no network in shell tests'); },
  agentFor: () => new http.Agent(),
  destroy: () => {},
} satisfies HttpClient;

export const fakeModules = {
  resolveBrand: () => brand,
  resolvePaths: (input) => {
    const configDir = path.join(root, 'config');
    const paths: AppPaths = {
      configDir,
      localDataDir: path.join(root, 'local'),
      cacheDir: path.join(root, 'cache'),
      localServerRoot: path.join(root, 'local', 'local-server'),
      localServerDataDir: path.join(root, 'data'),
      capsRoot: path.join(root, 'local'),
      resourceDir: input.resourceDir,
      webDir: path.join(root, 'web'),
      sharedDir: path.join(desktopDir, 'shared'),
      homeDir: input.home,
      electronUserData: path.join(configDir, 'electron'),
    };
    return paths;
  },
  createConfigStore: (paths): ConfigStore => {
    const file = path.join(paths.configDir, 'server.json');
    const defaults: AppConfig = { deployment_mode: 'remote', provision_mode: 'cloud_only', cloud_server_base: 'https://cloud.example.test', server_base: 'https://cloud.example.test', cookie_name: 'sid', insecure_tls: false };
    if (state.provisioned && !existsSync(file)) { mkdirSync(paths.configDir, { recursive: true }); writeFileSync(file, JSON.stringify(defaults)); }
    const load = () => view({ ...defaults, ...readJson<Partial<AppConfig>>(file, {}) });
    return {
      isProvisioned: () => existsSync(file),
      load,
      saveServerBase: (base) => { state.record('config.saveServerBase', base); },
      provision: (mode: ProvisionMode, localBase, cloudBase) => { state.record('config.provision', mode, localBase, cloudBase); },
      pendingInstallerMode: () => null,
      preselectProvisionMode: () => {},
      clearPendingInstallerMode: () => {},
      applyFixedDualMode: (cfg) => cfg,
    };
  },
  createPrefs: (paths) => {
    const file = path.join(paths.configDir, 'prefs.json');
    const read = () => readJson<{ close_action?: 'minimize' | 'exit' | null; ui_zoom?: number }>(file, {});
    const write = (patch: object) => { mkdirSync(paths.configDir, { recursive: true }); writeFileSync(file, JSON.stringify({ ...read(), ...patch })); };
    return {
      loadCloseAction: () => read().close_action ?? null,
      saveCloseAction: (action: 'minimize' | 'exit' | null) => write({ close_action: action }),
      loadUiZoom: () => read().ui_zoom ?? 1,
      saveUiZoom: (zoom: number) => write({ ui_zoom: zoom }),
    } satisfies Prefs;
  },
  currentTarget: () => 'darwin-aarch64',
  createLocalServerManager: () => localServer,
  loadOrCreateBridgeSecret: () => 'secret',
  loadOrCreateDeviceId: () => 'device',
  createHybridBridge: (deps) => ({
    context: {
      http: deps.http,
      cloudBase: deps.config.serverBaseTrimmed(),
      cookieName: deps.config.raw.cookie_name,
      session: deps.session,
      bridgeSecret: deps.bridgeSecret,
      deviceId: deps.deviceId,
      localBase: deps.localServer.serverBase,
      notifyChanged: () => {},
    },
    onCloudLogin: () => {},
    onLogout: () => {},
    clearCloudBridge: async () => {},
    bridgeSecret: deps.bridgeSecret,
    deviceId: deps.deviceId,
  } satisfies DesktopHybridBridge),
  createHttpClient: () => httpClient,
  createSessionState: () => sessionState(),
  createTokenStore: () => ({ load: () => state.token, save: () => {}, clear: () => {} }),
  createDeviceLogin: () => createDeviceLogin(),
  createSessionFlows: (input) => ({
    startupProbe: () => state.record('flows.startupProbe'),
    localSessionRestore: () => state.record('flows.localSessionRestore'),
    handleDeepLink: (url: string) => state.record('flows.handleDeepLink', url),
    logout: async () => state.record('flows.logout'),
    startDeviceLogin: () => state.record('flows.startDeviceLogin'),
    cancelDeviceLogin: () => state.record('flows.cancelDeviceLogin'),
    clearToLogin: () => state.record('flows.clearToLogin'),
    cancelLogin: async () => state.record('flows.cancelLogin'),
    clearDesktopSession: async () => { state.record('flows.clearDesktopSession'); return input.session.epoch.current(); },
    cancelAttempt: () => state.record('flows.cancelAttempt'),
    resetLoginState: async () => { state.record('flows.resetLoginState'); return true; },
    homeUrl: () => input.urls.home,
    waitingUrl: () => input.urls.waiting,
    loginIdleUrl: () => input.urls.loginIdle,
  } satisfies SessionFlows),
  startProxy: (deps) => startFakeProxy(deps),
  createUpdateService: () => ({
    start: () => { state.updateStarted = true; },
    checkInteractive: async () => state.record('update.checkInteractive'),
    stop: () => {},
    status: updateStatus,
    subscribe: () => () => {},
  }),
  updateStatus,
  subscribeUpdateStatus: () => () => {},
} satisfies ShellModules;

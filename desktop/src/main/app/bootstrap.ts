// Assemble the configured services and the first window, in startup order.
import { app, BrowserWindow, session as electronSession } from 'electron';
import { existsSync, mkdirSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { AppPaths, Brand, ConfigView } from '../contracts/index.ts';
import type { ShellPlatform } from '../platform/index.ts';
import { startBrowserHost, startRenderHost } from '../browser-host/index.ts';
import { buildTray } from '../menu/tray.ts';
import { createElectronBrowserBackend } from '../windows/browser-pages.ts';
import { registerShortcuts } from '../menu/shortcuts.ts';
import { grantsPermission, startPath } from '../navigation/policy.ts';
import type { DeepLinks } from './deep-link.ts';
import { createLifecycle, installActivateRestore } from './lifecycle.ts';
import type { ShellModules } from './modules.ts';
import { createShell, log } from './shell.ts';
import type { Shell, ShellRuntime } from './types.ts';

export interface Prepared {
  modules: ShellModules;
  platform: ShellPlatform;
  brand: Brand;
  paths: AppPaths;
  /** desktop/ in development, app.asar in packaged builds. */
  appRoot: string;
  deepLinks: DeepLinks;
}

/** Before 'ready': brand, paths and the Chromium profile directory (needs userData set early). */
export function prepare(modules: ShellModules, platform: ShellPlatform, appRoot: string, deepLinks: DeepLinks): Prepared {
  const brand = modules.resolveBrand({ appVersion: app.getVersion() });
  app.setName(brand.name);
  const extra = platform.pathInputs(app);
  const resolved = modules.resolvePaths({
    appData: app.getPath('appData'),
    localAppData: extra.localAppData,
    cache: extra.cache,
    home: app.getPath('home'),
    // Test hook: end-to-end runs keep every per-user directory under one root.
    profileRoot: process.env.HUGAGENT_DESKTOP_TEST_ROOT,
    resourceDir: app.isPackaged ? process.resourcesPath : appRoot,
    isPackaged: app.isPackaged,
    identifier: brand.appIdentifier,
  }, platform.name);
  const paths = platform.adjustPaths?.(resolved) ?? resolved;
  app.setPath('userData', paths.electronUserData);
  return { modules, platform, brand, paths, appRoot, deepLinks };
}

export async function bootstrap(p: Prepared): Promise<Shell> {
  const { modules: m, platform, brand, paths } = p;
  const lifecycle = createLifecycle(log, platform.relaunchOptions);

  // 2. Configuration directory.
  mkdirSync(paths.configDir, { recursive: true });
  platform.attach?.({ resourceDir: paths.resourceDir, appRoot: p.appRoot, configDir: paths.configDir, sharedDir: paths.sharedDir });
  const configStore = m.createConfigStore(paths, brand);
  const prefs = m.createPrefs(paths);
  const needsInitialization = !configStore.isProvisioned();
  let cfg: ConfigView = configStore.load();

  // 3. The NSIS installer's one-shot run-mode choice (hybrid-only bundles discard it).
  const localServer = m.createLocalServerManager({ brand, paths, platform });
  lifecycle.setLocalServer(localServer);
  if (brand.hybridOnly) {
    configStore.clearPendingInstallerMode();
  } else {
    const installerMode = configStore.pendingInstallerMode();
    if (installerMode) {
      if (installerMode === 'local_only') configStore.provision('local_only', localServer.serverBase, '');
      else configStore.preselectProvisionMode(installerMode);
      configStore.clearPendingInstallerMode();
      cfg = configStore.load();
    }
  }
  // 4. Hybrid-only first run: fix "local + cloud" in memory only.
  if (brand.hybridOnly && needsInitialization) cfg = configStore.applyFixedDualMode(cfg);

  // 5–6. Local server (background install/start once provisioned).
  const hybridLocal = cfg.provisionMode() === 'dual';
  localServer.setRuntimeSources([cfg.updateBase(), cfg.cloudBase(), brand.desktopUpdateBase]);
  const bridgeSecret = m.loadOrCreateBridgeSecret(paths);
  // Throws on a damaged file: before the local server is started, or it would outlive the failed launch.
  const deviceId = m.loadOrCreateDeviceId(paths);
  if (hybridLocal) localServer.setBridgeSecret(bridgeSecret);
  const localNeeded = cfg.usesLocalServer() || hybridLocal;
  // Browser workers drive this shell's Chromium; the endpoint must exist before the server starts.
  // Always on: first-run setup and a later switch to local mode start the server without a relaunch.
  // An idle host is one loopback socket; it opens pages only for a connected worker.
  // Skill rendering: macOS and Linux runtimes ship a relay instead of Chromium's headless shell.
  try {
    const backend = createElectronBrowserBackend({ framesOnGpu: platform.name === 'macos' });
    const browserHost = await startBrowserHost({
      backend,
      allowedRoots: [os.tmpdir(), paths.localServerDataDir],
      log: (message) => log('browser', message),
    });
    const renderHost = platform.name === 'windows' ? null : await startRenderHost({ backend, log: (message) => log('browser', message) });
    localServer.setBrowserHost({ cdpEndpoint: browserHost.endpoint, renderSocket: renderHost?.socketPath });
    lifecycle.onExit(() => browserHost.close());
    if (renderHost) lifecycle.onExit(() => renderHost.close());
  } catch (error) {
    log('browser', 'browser host unavailable; browser automation will report browser_host_unavailable', error);
  }
  // Read the payload manifests once: the same answer picks install/start and the first page.
  const needsInstall = !needsInitialization && localNeeded && localServer.needsInstall();
  if (!needsInitialization && localNeeded) {
    if (needsInstall) localServer.installInBackground();
    else localServer.startInBackground();
  }

  // Shared HTTP client: 10 s connect timeout, no system proxy, optional insecure TLS.
  const http = m.createHttpClient({ insecureTls: cfg.raw.insecure_tls });

  // 7. Saved token (validity is checked after the window appears) and device id.
  const tokens = m.createTokenStore(paths, platform.credentialStore);
  const token0 = tokens.load(cfg.serverBaseTrimmed());
  const sessionState = m.createSessionState(token0);
  const hybrid = hybridLocal
    ? m.createHybridBridge({ config: cfg, session: sessionState, localServer, bridgeSecret, deviceId, http })
    : null;
  if (token0) hybrid?.onCloudLogin(sessionState.epoch.current());
  const initModePrefill = !existsSync(path.join(paths.configDir, 'server.json')) && localServer.snapshot().supported
    ? 'local_only' as const
    : cfg.provisionMode();
  const deviceLogin = m.createDeviceLogin();

  const rt: ShellRuntime = {
    brand,
    paths,
    platform,
    configStore,
    prefs,
    config: cfg,
    session: sessionState,
    localServer,
    flows: null,
    update: null,
    hybridLocal,
    port: 0,
    preloadPath: path.join(p.appRoot, 'dist', 'preload', 'index.cjs'),
    iconDirs: [path.join(paths.resourceDir, 'icons'), path.join(p.appRoot, 'build', 'icons')],
  };
  const shell = createShell(rt, lifecycle);

  // 8. Proxy on 127.0.0.1:0 (the zoom channel is ShellHost.dispatchAction).
  const proxy = await m.startProxy({
    brand, paths, config: cfg, session: sessionState, localServer,
    shell: shell.host,
    http,
    initModePrefill,
    platformName: platform.name,
    chromeVariant: platform.chromeVariant,
    // Session flows exist only after the proxy port is known: read them lazily.
    logout: async () => {
      if (!rt.flows) throw new Error('session flows not ready');
      await rt.flows.logout();
    },
    loginView: () => deviceLogin.view(),
    updateStatus: m.updateStatus,
    bridgeSecret,
  });
  rt.port = proxy.port;
  // Push bridge/update changes to the page event channel.
  sessionState.onChange(() => proxy.emit('bridge', null));
  m.subscribeUpdateStatus((status) => proxy.emit('update', status));

  rt.flows = m.createSessionFlows({
    config: cfg, session: sessionState, tokens, deviceLogin, localServer, hybrid,
    shell: shell.host,
    urls: { home: shell.homeUrl(), waiting: shell.url('/__desktop/login?waiting=1'), loginIdle: shell.url('/__desktop/login') },
    http,
  });

  // 9. Deep links (runtime callback + dev registration).
  p.deepLinks.register(platform.registersProtocolAtRuntime, log);
  p.deepLinks.setHandler((url) => rt.flows?.handleDeepLink(url));

  electronSession.defaultSession.setPermissionRequestHandler((_wc, permission, decide) => decide(grantsPermission(permission)));
  // Page downloads (default partition = session windows).
  electronSession.defaultSession.on('will-download', (_event, item, wc) => {
    platform.handleDownload(item, BrowserWindow.fromWebContents(wc));
  });
  if (platform.restoresOnActivate) installActivateRestore(() => shell.windows.showMain());

  // 10. First window, straight to its final URL.
  const start = startPath({
    provisioned: !needsInitialization,
    usesLocalServer: cfg.usesLocalServer(),
    needsInstall: () => needsInstall,
    hasToken: token0 !== null,
  });
  shell.windows.build('main', shell.url(start));

  // 11. Session restore (local only) or startup probe (cloud).
  if (!needsInitialization && cfg.usesLocalServer()) rt.flows.localSessionRestore();
  if (!needsInitialization && !cfg.usesLocalServer()) rt.flows.startupProbe();

  // 12. Tray, 13. update monitor, 14. global shortcut.
  try {
    buildTray(shell);
  } catch (error) {
    log('tray', 'cannot create the tray icon', error);
  }
  try {
    rt.update = m.createUpdateService({
      brand, paths, updateBase: cfg.updateBase(), target: platform.target, shell: shell.host,
      install: async (pkg) => {
        // Through the lifecycle: app.exit() alone would leave the local server running.
        lifecycle.exit({ relaunch: (await platform.installUpdate(pkg)) === 'relaunch' });
        return new Promise<never>(() => {});
      },
      bundleKind: platform.bundleKind,
    });
    rt.update.start();
  } catch (error) {
    log('update', 'update monitor not started', error);
  }
  registerShortcuts(shell);
  return shell;
}

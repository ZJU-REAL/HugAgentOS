// Assemble the configured services and the first window, in startup order.
import { app, BrowserWindow, session as electronSession } from 'electron';
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import type { AppPaths, Brand, ConfigView } from '../contracts/index.ts';
import type { DesktopHybridBridge } from '../hybrid/index.ts';
import type { ShellPlatform } from '../platform/index.ts';
import { buildTray } from '../menu/tray.ts';
import { registerShortcuts } from '../menu/shortcuts.ts';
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

/** Start page from local facts only; reachability and token validity are checked after the window shows. */
export function startPath(input: { needsInitialization: boolean; usesLocalServer: boolean; localNeeded: boolean; needsInstall: boolean; hasToken: boolean }): string {
  if (input.needsInitialization) return '/__desktop/init';
  if (input.usesLocalServer || (input.localNeeded && input.needsInstall)) return '/__desktop/setup';
  if (input.hasToken) return '/';
  return '/__desktop/login';
}

export async function bootstrap(p: Prepared): Promise<Shell> {
  const { modules: m, platform, brand, paths } = p;
  const lifecycle = createLifecycle(log);

  // 2. Configuration directory.
  mkdirSync(paths.configDir, { recursive: true });
  platform.attach({ resourceDir: paths.resourceDir, appRoot: p.appRoot, configDir: paths.configDir, sharedDir: paths.sharedDir });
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
  if (hybridLocal) localServer.setBridgeSecret(bridgeSecret);
  const localNeeded = cfg.usesLocalServer() || hybridLocal;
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
  const migrated = platform.migrateLegacyCredentials?.({ configDir: paths.configDir, serverBase: cfg.serverBaseTrimmed() });
  if (migrated && migrated !== 'none') log('session', `legacy credential migration: ${migrated}`);
  const token0 = tokens.load(cfg.serverBaseTrimmed());
  const sessionState = m.createSessionState(token0);
  const deviceId = m.loadOrCreateDeviceId(paths);
  let hybrid: DesktopHybridBridge | null = null;
  if (hybridLocal) {
    hybrid = m.createHybridBridge({ config: cfg, session: sessionState, localServer, bridgeSecret, deviceId, http });
    if (token0) hybrid.onCloudLogin(sessionState.epoch.current());
  }
  const initModePrefill = !existsSync(path.join(paths.configDir, 'server.json')) && m.currentTarget(paths.resourceDir) !== 'unsupported'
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
    activeLocal: cfg.usesLocalServer(),
    provisionMode: cfg.provisionMode(),
    initModePrefill,
    cloudServerBase: cfg.cloudBase(),
    localBase: localServer.serverBase,
    hybridLocal,
    platformName: platform.name,
    chromeVariant: platform.chromeVariant,
    // Session flows exist only after the proxy port is known: read them lazily.
    logout: async () => {
      if (!rt.flows) throw new Error('session flows not ready');
      await rt.flows.logout();
    },
    sessionActive: () => sessionState.epoch.isActive(),
    bridgeSync: () => sessionState.snapshot().bridge,
    loginView: () => deviceLogin.view(),
    updateStatus: m.updateStatus,
    bridgeSecret,
  });
  rt.port = proxy.port;
  // Push bridge/update changes to the page event channel.
  sessionState.onChange(() => proxy.emit('bridge', null));
  m.subscribeUpdateStatus((status) => proxy.emit('update', status));
  app.once('will-quit', () => { void proxy.close().catch(() => {}); });

  rt.flows = m.createSessionFlows({
    brand, paths, config: cfg, configStore, session: sessionState, tokens, deviceLogin, localServer, hybrid,
    shell: shell.host,
    urls: { home: shell.homeUrl(), waiting: shell.waitingUrl(), loginIdle: shell.loginIdleUrl() },
    http,
  });

  // 9. Deep links (runtime callback + dev registration).
  p.deepLinks.register(platform.registersProtocolAtRuntime, log);
  p.deepLinks.setHandler((url) => rt.flows?.handleDeepLink(url));

  // Page downloads (default partition = session windows).
  electronSession.defaultSession.on('will-download', (_event, item, wc) => {
    platform.handleDownload(item, BrowserWindow.fromWebContents(wc) as BrowserWindow);
  });
  if (platform.restoresOnActivate) installActivateRestore(() => shell.windows.showMain());

  // 10. First window, straight to its final URL.
  const start = startPath({
    needsInitialization,
    usesLocalServer: cfg.usesLocalServer(),
    localNeeded,
    needsInstall,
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
      install: (pkg) => platform.installUpdate(pkg),
      bundleKind: platform.bundleKind,
    });
    rt.update.start();
    app.once('will-quit', () => rt.update?.stop());
  } catch (error) {
    log('update', 'update monitor not started', error);
  }
  registerShortcuts(shell);
  return shell;
}

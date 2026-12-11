// Offline local server managed by the desktop shell.
// Install, start, health and stop of the whole tree.
import path from 'node:path';
import { localServerBase } from '../config/index.ts';
import type { AppPaths, Brand, LocalServerManager, PayloadTarget, PlatformAdapter } from '../contracts/index.ts';
import { currentTarget, isWindowsTarget, needsInstall } from '../payload/index.ts';
import { installInBackground, prepareInBackground } from './installer.ts';
import { runtimeSources } from './runtime-download.ts';
import { ManagerState, type ManagerConfig } from './state.ts';
import { shutdown, startInBackground } from './supervisor.ts';


export type LocalServerPlatform = Pick<PlatformAdapter, 'spawnManaged' | 'findStaleServer' | 'killStaleServer'> &
  Partial<Pick<PlatformAdapter, 'target'>>;

export function managerConfig(deps: {
  brand: Brand;
  paths: AppPaths;
  platform: LocalServerPlatform;
  target?: PayloadTarget;
}): ManagerConfig {
  const { brand, paths, platform } = deps;
  const target = deps.target ?? currentTarget(paths.resourceDir, platform.target);
  const root = paths.localServerRoot;
  return {
    root,
    dataRoot: paths.localServerDataDir,
    bundleArchive: path.join(paths.resourceDir, 'server-ce.zip'),
    bundleManifest: path.join(paths.resourceDir, 'server-ce-manifest.json'),
    runtimeArchive: path.join(paths.resourceDir, 'runtime-core.tar.gz'),
    runtimeManifest: path.join(paths.resourceDir, 'runtime-manifest.json'),
    target,
    layout: { root, windows: isWindowsTarget(platform.target ?? target) },
    port: brand.localServerPort,
    serverBase: localServerBase(brand),
    serviceName: brand.localServiceName,
    scriptRunnerPort: brand.localScriptRunnerPort,
    mcpPortOffset: brand.localMcpPortOffset,
    spawnManaged: (cmd, args, opts) => platform.spawnManaged(cmd, args, opts),
    findStaleServer: (r, port) => platform.findStaleServer(r, port),
    killStaleServer: (pid) => platform.killStaleServer(pid),
  };
}

export function managerFromConfig(config: ManagerConfig): LocalServerManager {
  const state = new ManagerState(config);
  return {
    serverBase: config.serverBase,
    isInstalled: () => state.isInstalled(),
    needsInstall: () => needsInstall(state.payloadPaths()),
    installInBackground: () => void installInBackground(state),
    startInBackground: () => startInBackground(state),
    prepareInBackground: () => prepareInBackground(state),
    stop: () => shutdown(state),
    isReady: () => state.isReady(),
    reportedReady: () => state.status.ready,
    snapshot: () => ({ ...state.status, logs: [...state.status.logs] }),
    readyGeneration: () => state.readyGeneration,
    subscribe: (listener) => state.subscribe(listener),
    notifyChanged: () => state.notifyChanged(),
    // Set once per process; must happen before the first start.
    setBridgeSecret: (secret) => {
      state.bridgeSecret ??= secret;
    },
    // Tried in order: update source, cloud base, build-time release source.
    setRuntimeSources: (bases) => {
      state.runtimeSources ??= runtimeSources(bases);
    },
  };
}

export function createLocalServerManager(deps: {
  brand: Brand;
  paths: AppPaths;
  platform: LocalServerPlatform;
}): LocalServerManager {
  return managerFromConfig(managerConfig(deps));
}

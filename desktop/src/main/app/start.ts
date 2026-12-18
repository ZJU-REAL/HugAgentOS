// Process start: single-instance lock → prepare (before ready) → bootstrap (after ready).
import { app, dialog } from 'electron';
import path from 'node:path';
import { platform as currentPlatform } from '../platform/index.ts';
import { fmt, uiStrings } from '../strings/ui.ts';
import { errorText } from '../util/errors.ts';
import { bootstrap, prepare, type Prepared } from './bootstrap.ts';
import { createDeepLinks, deepLinksIn } from './deep-link.ts';
import type { ShellModules } from './modules.ts';
import type { Shell } from './types.ts';

export interface StartOptions {
  modules: ShellModules;
  /** desktop/ (dev) or the packaged app path; dist/preload lives under it. */
  appRoot?: string;
  onReady?(shell: Shell): void;
}

export function start(opts: StartOptions): void {
  const platform = currentPlatform();
  const appRoot = opts.appRoot ?? app.getAppPath();
  const deepLinks = createDeepLinks();
  let prepared: Prepared | undefined;
  try {
    prepared = prepare(opts.modules, platform, appRoot, deepLinks);
  } catch (error) {
    void app.whenReady().then(() => fail(error));
    return;
  }
  // The lock lives in userData, so it is taken after prepare() moved userData.
  if (!app.requestSingleInstanceLock()) {
    app.exit(0);
    return;
  }
  platform.configureBeforeReady(app);
  let shell: Shell | null = null;
  // A second launch (often from a hugagent:// link) hands its argv to this instance.
  app.on('second-instance', (_event, argv) => {
    for (const url of deepLinksIn(argv)) deepLinks.deliver(url);
    shell?.windows.showMain();
  });
  for (const url of deepLinksIn(process.argv)) deepLinks.deliver(url);
  void app.whenReady()
    .then(() => bootstrap(prepared!))
    .then((ready) => {
      shell = ready;
      opts.onReady?.(ready);
    })
    .catch(fail);

  function fail(error: unknown): void {
    const message = errorText(error);
    console.error('[bootstrap] startup failed', error);
    dialog.showErrorBox(prepared?.brand.name ?? app.getName(), fmt(uiStrings.startupFailed, { error: message }));
    app.exit(1);
  }
}

export function defaultAppRoot(mainFile: string): string {
  // dist/main/index.cjs → desktop/
  return path.resolve(path.dirname(mainFile), '..', '..');
}

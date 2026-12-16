// Process start: single-instance lock → prepare (before ready) → bootstrap (after ready).
import { app, dialog } from 'electron';
import { selectPlatform } from '../platform/index.ts';
import { fmt, uiStrings } from '../strings/ui.ts';
import { errorText } from '../util/errors.ts';
import { bootstrap, prepare, type Prepared } from './bootstrap.ts';
import type { ShellModules } from './modules.ts';
import type { Shell } from './types.ts';

export interface StartOptions {
  modules: ShellModules;
  /** desktop/ (dev) or the packaged app path; build/icons lives under it. */
  appRoot?: string;
  onReady?(shell: Shell): void;
}

export function start(opts: StartOptions): void {
  const platform = selectPlatform();
  const appRoot = opts.appRoot ?? app.getAppPath();
  let prepared: Prepared | undefined;
  try {
    prepared = prepare(opts.modules, platform, appRoot);
  } catch (error) {
    void app.whenReady().then(() => fail(error));
    return;
  }
  // The lock lives in userData, so it is taken after prepare() moved userData.
  if (!app.requestSingleInstanceLock()) {
    app.exit(0);
    return;
  }
  platform.configureBeforeReady?.(app);
  let shell: Shell | null = null;
  const { deepLinks } = prepared;
  // A second launch (often from a brand-scheme link) hands its argv to this instance.
  app.on('second-instance', (_event, argv) => {
    deepLinks.deliverFromArgv(argv);
    shell?.windows.showMain();
  });
  deepLinks.deliverFromArgv(process.argv);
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

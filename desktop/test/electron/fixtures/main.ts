// Test entry: the real shell with fake service modules. Exposes the live Shell and the
// fakes' call log on globalThis for Playwright's electronApp.evaluate().
import path from 'node:path';
import { start } from '../../../src/main/app/start.ts';
import { fakeModules, state } from './fake-modules.ts';

const desktopDir = path.resolve(__dirname, '..', '..', '..', '..');
start({
  modules: fakeModules,
  appRoot: desktopDir,
  onReady(shell) {
    (globalThis as Record<string, unknown>).__shellTest = { shell, state };
  },
});

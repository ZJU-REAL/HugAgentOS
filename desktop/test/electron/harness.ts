// Launches the real shell (fixtures/main.ts) with Playwright's _electron, each run in its own temporary profile root.
import { _electron, type ElectronApplication, type Page } from 'playwright';
import { mkdtempSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';

const here = import.meta.dirname;
const require = createRequire(import.meta.url);

export interface Launched {
  app: ElectronApplication;
  root: string;
  main: Page;
}

export async function launch(env: Record<string, string> = {}, root = mkdtempSync(path.join(os.tmpdir(), 'hug-shell-'))): Promise<Launched> {
  const executablePath = require('electron') as unknown as string;
  const app = await _electron.launch({
    executablePath,
    args: [path.join(here, 'fixtures')],
    env: { ...process.env, HUGAGENT_TEST_ROOT: root, ...env } as Record<string, string>,
  });
  const main = await app.firstWindow();
  await main.waitForURL((url) => url.protocol === 'http:', { waitUntil: 'load', timeout: 20_000 });
  await waitFor(app, () => !!(globalThis as any).__shellTest);
  return { app, root, main };
}

/** Poll a main-process predicate. */
export async function waitFor(app: ElectronApplication, fn: (electron: any) => unknown, timeout = 10_000): Promise<void> {
  const deadline = Date.now() + timeout;
  for (;;) {
    if (await app.evaluate(fn as any)) return;
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${fn.toString()}`);
    await new Promise((r) => setTimeout(r, 100));
  }
}

/** Find a renderer page by URL substring. */
export async function pageMatching(app: ElectronApplication, part: string, timeout = 10_000): Promise<Page> {
  const deadline = Date.now() + timeout;
  for (;;) {
    const page = app.windows().find((w) => w.url().includes(part));
    if (page) return page;
    if (Date.now() > deadline) throw new Error(`no window with ${part}`);
    await new Promise((r) => setTimeout(r, 100));
  }
}

/** Stop app.exit()/app.relaunch() from ending the test process; record them instead. */
export async function trapExit(app: ElectronApplication): Promise<void> {
  await app.evaluate(({ app: a }) => {
    const g = globalThis as any;
    g.__exits = [];
    (a as any).exit = (code: number) => g.__exits.push(['exit', code]);
    (a as any).relaunch = () => g.__exits.push(['relaunch']);
  });
}

export async function calls(app: ElectronApplication): Promise<string[]> {
  return app.evaluate(() => (globalThis as any).__shellTest.state.calls.map((c: { name: string }) => c.name));
}

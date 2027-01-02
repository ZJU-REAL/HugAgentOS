/// <reference lib="dom" />
// Playwright _electron integration tests of the ui-shell with fake service modules (fixtures/fake-modules.ts).
import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { mainWindowDimensions } from '../../src/main/windows/sizing.ts';
import { calls, launch, pageMatching, trapExit, waitFor, type Launched } from './harness.ts';

const isMac = process.platform === 'darwin';
let t: Launched;

/** BrowserWindow facts by label, evaluated in the main process. */
async function win(label: string) {
  return t.app.evaluate((_e, l) => {
    const w = (globalThis as any).__shellTest.shell.windows.get(l);
    if (!w) return null;
    return { content: w.getContentBounds(), visible: w.isVisible(), alwaysOnTop: w.isAlwaysOnTop(), closable: w.isClosable(), zoom: w.webContents.getZoomFactor() };
  }, label);
}

async function navigate(label: string, url: string) {
  await t.app.evaluate((_e, [l, u]) => {
    const w = (globalThis as any).__shellTest.shell.windows.get(l);
    void w.webContents.executeJavaScript(`window.location.href=${JSON.stringify(u)}`);
  }, [label, url] as const);
  await new Promise((r) => setTimeout(r, 300));
}

const origin = () => new URL(t.main.url()).origin;
const prefsFile = (root: string) => path.join(root, 'AppData', 'com.hugagent.desktop.test', 'prefs.json');
/** Waits until prefs.json holds this zoom (writes are debounced). */
async function savedZoom(value: number) {
  const read = () => (existsSync(prefsFile(t.root)) ? JSON.parse(readFileSync(prefsFile(t.root), 'utf8')).ui_zoom : undefined);
  for (let i = 0; i < 50 && read() !== value; i++) await new Promise((r) => setTimeout(r, 50));
  assert.equal(read(), value);
}

/** Answers every native message box with this button and records it. */
const answer = (response: number) => t.app.evaluate(({ dialog }, r) => {
  const g = globalThis as any;
  (dialog as any).showMessageBox = async (...args: any[]) => { g.__dialogs.push(args[args.length - 1]); return { response: r, checkboxChecked: false }; };
}, response);
/** Leave/stay questions so far. */
const asked = () => t.app.evaluate(() => (globalThis as any).__dialogs.filter((d: any) => d.type === 'question').length);
/** Leaves unsaved edits in the main window. */
const edit = () => t.app.evaluate(async () => {
  await (globalThis as any).__shellTest.shell.windows.get('main').webContents.executeJavaScript(
    "window.__edited=true;window.addEventListener('beforeunload',(e)=>{e.preventDefault();e.returnValue='x';})", true);
});
const edited = () => t.main.evaluate(() => (window as any).__edited === true);

describe('ui-shell', () => {
  before(async () => {
    t = await launch();
    await trapExit(t.app);
    // Native message boxes would block the run.
    await t.app.evaluate(() => { (globalThis as any).__dialogs = []; });
    await answer(0);
  });
  after(() => { t.app.process().kill(); });

  it('boots a cloud config: startup probe, update monitor, main at / sized for the screen', async () => {
    const names = await calls(t.app);
    assert.ok(names.includes('flows.startupProbe'));
    assert.ok(!names.includes('flows.localSessionRestore'));
    assert.equal(await t.app.evaluate(() => (globalThis as any).__shellTest.state.updateStarted), true);
    assert.equal(new URL(t.main.url()).pathname, '/');
    const display = await t.app.evaluate(({ screen }) => { const d = screen.getPrimaryDisplay(); return { size: d.size, scaleFactor: d.scaleFactor }; });
    const want = mainWindowDimensions(display);
    const { content } = (await win('main'))!;
    assert.deepEqual([content.width, content.height], [Math.round(want.width), Math.round(want.height)]);
  });

  it('zoom: menu action steps the ladder, persists, survives reload; Ctrl+wheel/hotkeys go through /__desktop/zoom', async () => {
    await t.app.evaluate(({ Menu }) => {
      const item = Menu.getApplicationMenu()?.getMenuItemById('zoom_in');
      if (item) item.click(); else (globalThis as any).__shellTest.shell.dispatch('zoom_in');
    });
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor() > 1.09);
    await savedZoom(1.1);
    await t.main.reload();
    await t.main.waitForSelector('#ready');
    assert.equal((await win('main'))!.zoom, 1.1);
    await t.main.evaluate(() => fetch('/__desktop/zoom/zoom_in', { method: 'POST' }));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor() > 1.2);
    assert.equal((await win('main'))!.zoom, 1.25);
    await t.main.evaluate(() => fetch('/__desktop/zoom/zoom_reset', { method: 'POST' }));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor() === 1);
    await savedZoom(1);
  });

  it('window.open denies non-HTTPS, loopback and proxy-origin URLs', async () => {
    const before = t.app.windows().length;
    for (const url of ['http://example.com/', 'file:///etc/passwd', 'javascript:void(0)', 'data:text/html,x', 'about:blank', 'https://127.0.0.1/', `${origin()}/`]) {
      const denied = await t.main.evaluate((target) => window.open(target) === null, url);
      assert.equal(denied, true, url);
    }
    await new Promise((r) => setTimeout(r, 300));
    assert.equal(t.app.windows().length, before);
  });

  it('sentinels: login flows, external and login-landing navigations', async () => {
    const logouts = async () => (await calls(t.app)).filter((name) => name === 'flows.logout').length;
    const before = await logouts();
    await navigate('main', '/__desktop/open-login');
    await navigate('main', '/__desktop/cancel-login');
    await navigate('main', 'https://example.com/');
    await navigate('main', '/login');
    await navigate('main', `${origin()}/login/x`);
    const names = await calls(t.app);
    assert.ok(names.includes('flows.startDeviceLogin'));
    assert.ok(names.includes('flows.cancelDeviceLogin'));
    assert.equal((await logouts()) - before, 3);
    assert.equal(new URL(t.main.url()).pathname, '/');
  });

  it('sentinels: /__desktop/win minimize, toggle-maximize', async () => {
    await navigate('main', '/__desktop/win?action=toggle-maximize');
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').isMaximized());
    await navigate('main', '/__desktop/win?action=toggle-maximize');
    await waitFor(t.app, () => !(globalThis as any).__shellTest.shell.windows.get('main').isMaximized());
    await navigate('main', '/__desktop/win?action=minimize');
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').isMinimized());
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.showMain());
    await waitFor(t.app, () => !(globalThis as any).__shellTest.shell.windows.get('main').isMinimized());
  });

  it('unsaved edits: window buttons still work, leaving asks, the login card does not', async () => {
    await edit();
    await navigate('main', '/__desktop/win?action=toggle-maximize');
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').isMaximized());
    await navigate('main', '/__desktop/win?action=toggle-maximize');
    assert.equal(await asked(), 0);
    await answer(1);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('reload'));
    await waitFor(t.app, () => (globalThis as any).__dialogs.some((d: any) => d.type === 'question'));
    assert.equal(await edited(), true, 'staying keeps the edits');
    await answer(0);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('new_chat', 'main'));
    await t.main.waitForFunction(() => (window as any).__edited === undefined && !!document.getElementById('ready'));
    assert.equal(await asked(), 2);
    await edit();
    await t.app.evaluate(() => { const s = (globalThis as any).__shellTest.shell; s.windows.navigateSessionWindows(s.url('/__desktop/login')); });
    await t.main.waitForURL('**/__desktop/login');
    assert.equal(await asked(), 2);
    await navigate('main', '/');
    await t.main.waitForSelector('#ready');
  });

  it('menu sentinel new_window opens main-1; closing extra windows vs. the main anchor', async () => {
    await navigate('main', '/__desktop/menu?action=new_window');
    await waitFor(t.app, () => !!(globalThis as any).__shellTest.shell.windows.get('main-1'));
    const extra = await pageMatching(t.app, '/', 5000);
    assert.ok(extra);
    // main-1 visible → closing main only hides it (tray/reopen anchor).
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.get('main').close());
    await new Promise((r) => setTimeout(r, 200));
    let main = (await win('main'))!;
    assert.equal(main.visible, false);
    // Last visible desktop window: macOS hides it as well instead of destroying.
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.get('main-1').close());
    await new Promise((r) => setTimeout(r, 300));
    const extraAfter = await win('main-1');
    if (isMac) assert.equal(extraAfter?.visible ?? false, false);
    // Dock activate with no visible window restores the active desktop window.
    await t.app.evaluate(({ app }) => { app.emit('activate', {}, false); });
    await new Promise((r) => setTimeout(r, 300));
    main = (await win('main'))!;
    const anyVisible = main.visible || !!(await win('main-1'))?.visible;
    assert.equal(anyVisible, true);
    await t.app.evaluate(() => { const s = (globalThis as any).__shellTest.shell; s.windows.get('main-1')?.destroy(); s.windows.get('main').show(); });
  });

  it('close confirm stays on top; the remembered choice is saved', async () => {
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.openCloseConfirm('main'));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('close-confirm')?.isVisible());
    assert.equal((await win('close-confirm'))!.alwaysOnTop, true);
    await navigate('close-confirm', '/__desktop/close-decide?action=minimize&remember=1');
    await waitFor(t.app, () => !(globalThis as any).__shellTest.shell.windows.get('close-confirm'));
    assert.equal((await win('main'))!.visible, false);
    assert.equal(await t.app.evaluate(() => (globalThis as any).__shellTest.shell.rt.prefs.loadCloseAction()), 'minimize');
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.showMain());
  });

  it('quick ask stays on top, toggles and falls back to main without a session', async () => {
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.toggleQuickAsk());
    await waitFor(t.app, () => !!(globalThis as any).__shellTest.shell.windows.get('quickask'));
    const page = await pageMatching(t.app, 'quickask=1');
    await page.waitForSelector('#ready');
    assert.equal((await win('quickask'))!.alwaysOnTop, true);
    assert.equal(await page.evaluate(() => !!document.getElementById('hugagent-mac-titlebar')), false);
    await t.app.evaluate(() => { const w = (globalThis as any).__shellTest.shell.windows.get('quickask'); w.show(); w.focus(); });
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('quickask').isFocused());
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.toggleQuickAsk());
    await waitFor(t.app, () => !(globalThis as any).__shellTest.shell.windows.get('quickask').isVisible());
    await t.app.evaluate(() => { const g = (globalThis as any).__shellTest; g.state.session.clear(g.state.session.epoch.current()); g.shell.windows.get('main').hide(); g.shell.windows.toggleQuickAsk(); });
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').isVisible());
    assert.equal((await win('quickask'))!.visible, false);
    await t.app.evaluate(() => { const s = (globalThis as any).__shellTest.state.session; s.accept(s.epoch.current(), 'test-token'); });
  });

  it('update progress cannot be closed by the user; driven through ShellHost', async () => {
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.host.updateProgress.show());
    const page = await pageMatching(t.app, '/__desktop/update-progress');
    await page.waitForLoadState();
    assert.equal(await t.app.evaluate(({ BrowserWindow }) =>
      BrowserWindow.getAllWindows().find((b) => b.webContents.getURL().includes('update-progress'))!.isClosable()), false);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.host.updateProgress.set({ phase: 'download', percent: 42, downloadedMb: 4.2, totalMb: 10 }));
    await page.waitForFunction(() => document.getElementById('p')?.textContent === '42%');
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.host.updateProgress.close());
    await waitFor(t.app, ({ BrowserWindow }: any) => !BrowserWindow.getAllWindows().some((b: any) => b.webContents.getURL().includes('update-progress')));
  });

  it('sentinels (last: exit leaves the shell quitting): config changes relaunch; save-server confirms first; the menu opens the server page', async () => {
    // A link in the app's own pages (a chat message) cannot repoint the client.
    await navigate('main', '/__desktop/provision?mode=cloud&base=https://evil.test');
    assert.ok(!(await calls(t.app)).includes('config.provision'));
    await navigate('main', '/__desktop/init');
    await navigate('main', '/__desktop/provision?mode=cloud&base=https://x.test');
    await navigate('main', '/__desktop/activate-local');
    await navigate('main', '/__desktop/save-server?base=https://y.test');
    await new Promise((r) => setTimeout(r, 300));
    const names = await calls(t.app);
    assert.ok(names.includes('config.provision'));
    assert.ok(names.includes('config.saveServerBase'));
    const dialogs = await t.app.evaluate(() => (globalThis as any).__dialogs.map((d: any) => d.message));
    assert.ok(dialogs.includes('服务器地址已保存，点击确定重启客户端生效。'));
    // Each relaunching sentinel requested exit; the trapped exit only runs once (idempotent).
    const exits = await t.app.evaluate(() => (globalThis as any).__exits);
    assert.deepEqual(exits[0], ['relaunch']);
    assert.ok(exits.some((e: unknown[]) => e[0] === 'exit'));
    // app.exit() emits no 'will-quit': the exit path itself removes the render socket directory.
    const socket = await t.app.evaluate(() => (globalThis as any).__shellTest.state.browserHost?.renderSocket);
    if (process.platform !== 'win32') assert.equal(existsSync(path.dirname(socket)), false, socket);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('server_config'));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getURL().includes('/__desktop/server-config'));
    await navigate('main', '/');
    await t.main.waitForSelector('#ready');
  });
});

describe('ui-shell launches', () => {
  it('saved zoom is restored at launch; a crashed page is loaded again', async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'hug-shell-'));
    mkdirSync(path.dirname(prefsFile(root)), { recursive: true });
    writeFileSync(prefsFile(root), '{"close_action":null,"ui_zoom":1.1}');
    const saved = await launch({}, root);
    try {
      assert.equal(await saved.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor()), 1.1);
      await saved.app.evaluate(() => {
        const wc = (globalThis as any).__shellTest.shell.windows.get('main').webContents;
        wc.once('did-finish-load', () => { (globalThis as any).__reloaded = true; });
        wc.forcefullyCrashRenderer();
      });
      await waitFor(saved.app, () => (globalThis as any).__reloaded && !(globalThis as any).__shellTest.shell.windows.get('main').webContents.isCrashed());
    } finally {
      saved.app.process().kill();
    }
  });

  it('first run opens /__desktop/init and skips probe/restore', async () => {
    const fresh = await launch({ HUGAGENT_TEST_PROVISIONED: '0' });
    try {
      assert.equal(new URL(fresh.main.url()).pathname, '/__desktop/init');
      const names = await calls(fresh.app);
      assert.ok(!names.includes('flows.startupProbe'));
      assert.ok(!names.includes('localServer.start'));
    } finally {
      fresh.app.process().kill();
    }
  });

});

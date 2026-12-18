/// <reference lib="dom" />
// Playwright _electron integration tests of the ui-shell: window parameters, sentinels, menus,
// zoom persistence and close behaviour. Service modules are fakes (fixtures/fake-modules.ts).
import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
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
    const [minOuterW, minOuterH] = w.getMinimumSize();
    const outer = w.getBounds();
    const inner = w.getContentBounds();
    // getMinimumSize() is the frame size; report the content minimum.
    const minW = minOuterW - (outer.width - inner.width);
    const minH = minOuterH - (outer.height - inner.height);
    return {
      title: w.getTitle(), content: w.getContentBounds(), minW, minH, visible: w.isVisible(),
      alwaysOnTop: w.isAlwaysOnTop(), resizable: w.isResizable(), minimizable: w.isMinimizable(),
      maximizable: w.isMaximizable(), closable: w.isClosable(), minimized: w.isMinimized(), maximized: w.isMaximized(),
      url: w.webContents.getURL(), zoom: w.webContents.getZoomFactor(),
      buttons: typeof w.getWindowButtonPosition === 'function' ? w.getWindowButtonPosition() : null,
    };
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
const prefsFile = () => path.join(t.root, 'config', 'prefs.json');
const readPrefs = () => JSON.parse(readFileSync(prefsFile(), 'utf8')) as { ui_zoom?: number; close_action?: string };

describe('ui-shell', () => {
  before(async () => {
    t = await launch();
    await trapExit(t.app);
    // Native message boxes would block the run: answer OK and record them.
    await t.app.evaluate(({ dialog }) => {
      const g = globalThis as any;
      g.__dialogs = [];
      (dialog as any).showMessageBox = async (...args: any[]) => { g.__dialogs.push(args[args.length - 1]); return { response: 0, checkboxChecked: false }; };
    });
  });
  after(() => { t.app.process().kill(); });

  it('boots in order: cloud config → startup probe, update monitor, main at /', async () => {
    const names = await calls(t.app);
    assert.ok(names.includes('localServer.setRuntimeSources'));
    assert.ok(names.includes('flows.startupProbe'));
    assert.ok(!names.includes('flows.localSessionRestore'));
    assert.equal(await t.app.evaluate(() => (globalThis as any).__shellTest.state.updateStarted), true);
    assert.equal(new URL(t.main.url()).pathname, '/');
    await t.app.evaluate(() => (globalThis as any).__shellTest.state.proxyDeps.logout());
    assert.ok((await calls(t.app)).includes('flows.logout'));
  });

  it('main window: adaptive size, minimum size, brand title, platform chrome', async () => {
    const display = await t.app.evaluate(({ screen }) => { const d = screen.getPrimaryDisplay(); return { size: d.size, scaleFactor: d.scaleFactor }; });
    const want = mainWindowDimensions(display);
    const w = (await win('main'))!;
    assert.equal(w.title, 'HugAgentOS');
    assert.equal(w.content.width, Math.round(want.width));
    assert.equal(w.content.height, Math.round(want.height));
    assert.equal(w.minW, Math.round(want.minWidth));
    assert.equal(w.minH, Math.round(want.minHeight));
    if (isMac) {
      assert.deepEqual(w.buttons, { x: 18, y: 13 });
      assert.equal(await t.main.evaluate(() => document.documentElement.dataset.desktopPlatform), 'macos');
      assert.ok(await t.main.$('#hugagent-mac-titlebar'));
    }
  });

  it('drag regions from page CSS: title-row surfaces drag, their controls stay clickable', async () => {
    await t.main.waitForFunction(() => getComputedStyle(document.getElementById('topbar')!).getPropertyValue('-webkit-app-region') === 'drag', null, { timeout: 5000 }).catch(() => {});
    const regions = await t.main.evaluate(() => {
      const style = (sel: string) => (getComputedStyle(document.querySelector(sel)!) as any).webkitAppRegion ?? getComputedStyle(document.querySelector(sel)!).getPropertyValue('-webkit-app-region');
      return { bar: style('#topbar'), title: style('#title'), button: style('#topbar-button') };
    });
    assert.equal(regions.bar, 'drag');
    // app-region is not inherited: the title is inside the bar's drag box without its own value.
    assert.notEqual(regions.title, 'no-drag');
    assert.equal(regions.button, 'no-drag');
    await t.main.click('#topbar-button');
    assert.equal(await t.main.evaluate(() => document.body.dataset.clicked), '1');
  });

  it('macOS application menu has the expected items', { skip: !isMac }, async () => {
    const menu = await t.app.evaluate(({ Menu }) => Menu.getApplicationMenu()!.items.map((top) => ({
      label: top.label,
      items: top.submenu!.items.map((i) => (i.type === 'separator' ? '-' : `${i.id && !/^\d+$/.test(i.id) ? i.id : i.role}|${i.label}|${(i as any).accelerator ?? ''}`)),
    })));
    assert.deepEqual(menu.map((m) => m.label), ['HugAgentOS', '文件', '编辑', '显示', '窗口', '帮助']);
    assert.deepEqual(menu[1]!.items, [
      // cloud_only (the fake config): no 打开文件夹… (only shown when local-capable).
      'new_window|新建窗口|CmdOrCtrl+Shift+N', 'new_chat|新建对话|', 'run_mode|运行模式…|', 'local_server|本机服务…|', '-', 'quit|Quit HugAgentOS|CommandOrControl+Q',
    ]);
    assert.deepEqual(menu[3]!.items, [
      'reload|重新加载|', '-', 'zoom_in|放大|CmdOrCtrl+Plus', 'zoom_out|缩小|CmdOrCtrl+-', 'zoom_reset|实际大小|CmdOrCtrl+0', '-', 'togglefullscreen|Toggle Full Screen|Control+Command+F',
    ]);
    assert.deepEqual(menu[0]!.items.filter((i) => i !== '-').map((i) => i.split('|')[1]), [
      'About HugAgentOS', '设置…', '检查更新…', 'Services', 'Hide HugAgentOS', 'Hide Others', 'Show All', 'Quit HugAgentOS',
    ]);
    assert.deepEqual(menu[5]!.items, ['website|访问官网|']);
  });

  it('zoom: menu action steps the ladder, persists, survives reload; Ctrl+wheel/hotkeys go through /__desktop/zoom', async () => {
    await t.app.evaluate(({ Menu }) => {
      const item = Menu.getApplicationMenu()?.getMenuItemById('zoom_in');
      if (item) item.click(); else (globalThis as any).__shellTest.shell.dispatch('zoom_in');
    });
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor() > 1.09);
    await new Promise((r) => setTimeout(r, 100));
    assert.equal(readPrefs().ui_zoom, 1.1);
    await t.main.reload();
    await t.main.waitForSelector('#ready');
    assert.equal((await win('main'))!.zoom, 1.1);
    await t.main.evaluate(() => fetch('/__desktop/zoom/zoom_in', { method: 'POST' }));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor() > 1.2);
    assert.equal((await win('main'))!.zoom, 1.25);
    await t.main.evaluate(() => fetch('/__desktop/zoom/zoom_reset', { method: 'POST' }));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor() === 1);
    await new Promise((r) => setTimeout(r, 100));
    assert.equal(readPrefs().ui_zoom, 1);
  });

  it('window.open is always denied', async () => {
    const before = t.app.windows().length;
    const opened = await t.main.evaluate(() => window.open('https://example.com/') === null);
    assert.equal(opened, true);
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
    await navigate('main', `${origin()}/mock-sso/x`);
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
    const answer = (response: number) => t.app.evaluate(({ dialog }, r) => {
      const g = globalThis as any;
      (dialog as any).showMessageBox = async (...args: any[]) => { g.__dialogs.push(args[args.length - 1]); return { response: r, checkboxChecked: false }; };
    }, response);
    const asked = () => t.app.evaluate(() => (globalThis as any).__dialogs.filter((d: any) => d.type === 'question').length);
    const edit = () => t.app.evaluate(async () => {
      await (globalThis as any).__shellTest.shell.windows.get('main').webContents.executeJavaScript(
        "window.__edited=true;window.addEventListener('beforeunload',(e)=>{e.preventDefault();e.returnValue='x';})", true);
    });
    const edited = () => t.main.evaluate(() => (window as any).__edited === true);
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
    await navigate('main', '/');
    await t.main.waitForFunction(() => (window as any).__edited === undefined && !!document.getElementById('ready'));
    assert.equal(await asked(), 2);
    await edit();
    await t.app.evaluate(() => { const s = (globalThis as any).__shellTest.shell; s.windows.navigateSessionWindows(s.url('/__desktop/login')); });
    await t.main.waitForURL('**/__desktop/login');
    assert.equal(await asked(), 2);
    await navigate('main', '/');
    await t.main.waitForSelector('#ready');
  });

  it('shell-started loads (New Chat) ask a page with unsaved edits first', async () => {
    const answer = (response: number) => t.app.evaluate(({ dialog }, r) => {
      const g = globalThis as any;
      (dialog as any).showMessageBox = async (...args: any[]) => { g.__dialogs.push(args[args.length - 1]); return { response: r, checkboxChecked: false }; };
    }, response);
    const asked = () => t.app.evaluate(() => (globalThis as any).__dialogs.filter((d: any) => d.type === 'question').length);
    await navigate('main', '/');
    await t.main.waitForURL((url) => url.pathname === '/');
    await t.main.waitForSelector('#ready');
    const before = await asked();
    await t.app.evaluate(async () => {
      await (globalThis as any).__shellTest.shell.windows.get('main').webContents.executeJavaScript(
        "window.__edited=true;window.addEventListener('beforeunload',(e)=>{e.preventDefault();e.returnValue='x';})", true);
    });
    await answer(1);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('new_chat', 'main'));
    for (let i = 0; (await asked()) === before; i++) {
      assert.ok(i < 100, 'New Chat did not ask');
      await new Promise((r) => setTimeout(r, 100));
    }
    assert.equal(await t.main.evaluate(() => (window as any).__edited === true), true, 'staying keeps the edits');
    await answer(0);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('new_chat', 'main'));
    await t.main.waitForFunction(() => (window as any).__edited === undefined && !!document.getElementById('ready'));
    assert.equal(await asked(), before + 2);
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

  it('close confirm: 460×196 web window, shown after load; remembered choice is saved', async () => {
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.openCloseConfirm('main'));
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('close-confirm')?.isVisible());
    const w = (await win('close-confirm'))!;
    assert.deepEqual([w.content.width, w.content.height], [460, 196]);
    assert.equal(w.title, 'HugAgentOS');
    assert.equal(w.alwaysOnTop, true);
    assert.equal(w.resizable, false);
    assert.equal(w.minimizable, false);
    assert.equal(w.maximizable, false);
    assert.equal(w.zoom, 1);
    await navigate('close-confirm', '/__desktop/close-decide?action=minimize&remember=1');
    await waitFor(t.app, () => !(globalThis as any).__shellTest.shell.windows.get('close-confirm'));
    assert.equal((await win('main'))!.visible, false);
    assert.equal(readPrefs().close_action, 'minimize');
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.showMain());
  });

  it('quick ask: 680×540, min 480×360, on top, compact URL; toggles; falls back to main without a session', async () => {
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.toggleQuickAsk());
    await waitFor(t.app, () => !!(globalThis as any).__shellTest.shell.windows.get('quickask'));
    const page = await pageMatching(t.app, 'quickask=1');
    await page.waitForSelector('#ready');
    const w = (await win('quickask'))!;
    assert.equal(w.title, 'HugAgentOS · 快速问答');
    assert.deepEqual([w.content.width, w.content.height, w.minW, w.minH], [680, 540, 480, 360]);
    assert.equal(w.alwaysOnTop, true);
    assert.equal(await page.evaluate(() => !!document.getElementById('hugagent-mac-titlebar')), false);
    await t.app.evaluate(() => { const w = (globalThis as any).__shellTest.shell.windows.get('quickask'); w.show(); w.focus(); });
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('quickask').isFocused());
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.toggleQuickAsk());
    await waitFor(t.app, () => !(globalThis as any).__shellTest.shell.windows.get('quickask').isVisible());
    await t.app.evaluate(() => { const g = (globalThis as any).__shellTest; g.state.token = null; g.shell.windows.get('main').hide(); g.shell.windows.toggleQuickAsk(); });
    await waitFor(t.app, () => (globalThis as any).__shellTest.shell.windows.get('main').isVisible());
    assert.equal((await win('quickask'))!.visible, false);
    await t.app.evaluate(() => { (globalThis as any).__shellTest.state.token = 'test-token'; });
  });

  it('update progress: 460×168, not closable, minimizable; driven through ShellHost', async () => {
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.host.updateProgress.show());
    const page = await pageMatching(t.app, '/__desktop/update-progress');
    await page.waitForLoadState();
    const w = await t.app.evaluate(({ BrowserWindow }) => {
      const view = BrowserWindow.getAllWindows().find((b) => b.webContents.getURL().includes('update-progress'))!;
      return { title: view.getTitle(), content: view.getContentBounds(), closable: view.isClosable(), minimizable: view.isMinimizable(), resizable: view.isResizable(), onTop: view.isAlwaysOnTop() };
    });
    assert.equal(w.title, 'HugAgentOS 更新');
    assert.deepEqual([w.content.width, w.content.height], [460, 168]);
    assert.deepEqual([w.closable, w.minimizable, w.resizable, w.onTop], [false, true, false, false]);
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.host.updateProgress.set({ phase: 'download', percent: 42, downloadedMb: 4.2, totalMb: 10 }));
    await page.waitForFunction(() => document.getElementById('p')?.textContent === '42%');
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.host.updateProgress.close());
    await waitFor(t.app, ({ BrowserWindow }: any) => !BrowserWindow.getAllWindows().some((b: any) => b.webContents.getURL().includes('update-progress')));
  });

  it('tray-equivalent actions: new_chat navigates home, show_main shows the window', async () => {
    await navigate('main', '/__desktop/setup');
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('new_chat'));
    await waitFor(t.app, () => new URL((globalThis as any).__shellTest.shell.windows.get('main').webContents.getURL()).pathname === '/');
    await t.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('check_update'));
    await new Promise((r) => setTimeout(r, 100));
    assert.ok((await calls(t.app)).includes('update.checkInteractive'));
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

describe('ui-shell persistence', () => {
  it('zoom restored from prefs.json on the next launch', async () => {
    const first = await launch();
    await first.app.evaluate(() => (globalThis as any).__shellTest.shell.dispatch('zoom_in'));
    await new Promise((r) => setTimeout(r, 300));
    first.app.process().kill();
    await new Promise((r) => setTimeout(r, 500));
    const second = await launch({}, first.root);
    try {
      const zoom = await second.app.evaluate(() => (globalThis as any).__shellTest.shell.windows.get('main').webContents.getZoomFactor());
      assert.equal(zoom, 1.1);
    } finally {
      second.app.process().kill();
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

  it('a crashed page is loaded again', async () => {
    const crashed = await launch();
    try {
      await crashed.app.evaluate(() => {
        const wc = (globalThis as any).__shellTest.shell.windows.get('main').webContents;
        wc.once('did-finish-load', () => { (globalThis as any).__reloaded = true; });
        wc.forcefullyCrashRenderer();
      });
      await waitFor(crashed.app, () => (globalThis as any).__reloaded && !(globalThis as any).__shellTest.shell.windows.get('main').webContents.isCrashed());
    } finally {
      crashed.app.process().kill();
    }
  });
});

// Window labels, the main/quick-ask factories, session navigation, show/focus.
import { BrowserWindow, dialog, screen } from 'electron';
import { uiStrings, fmt } from '../strings/ui.ts';
import type { Shell, WindowRegistry } from '../app/types.ts';
import { errorText } from '../util/errors.ts';
import { attachShellWindow } from './attach.ts';
import { openCloseConfirm } from './close-confirm.ts';
import { isDesktopWindow, isSessionWindow, QUICKASK } from './labels.ts';
import { mainWindowDimensions } from './sizing.ts';
import { sessionWebPreferences } from './web-prefs.ts';
import { fixedWindowOptions, windowSpecs } from './specs.ts';

export function showWindow(win: BrowserWindow | null): void {
  if (!win || win.isDestroyed()) return;
  win.show();
  if (win.isMinimized()) win.restore();
  win.focus();
}

/** Start path of a new desktop window. */
export function startPathForNewWindow(input: { provisioned: boolean; usesLocalServer: boolean; hybridLocal: boolean; needsInstall: () => boolean; hasToken: boolean }): string {
  if (!input.provisioned) return '/__desktop/init';
  if (input.usesLocalServer || (input.hybridLocal && input.needsInstall())) return '/__desktop/setup';
  if (input.hasToken) return '/';
  return '/__desktop/login';
}

export function createWindowRegistry(shell: () => Shell): WindowRegistry {
  const windows = new Map<string, BrowserWindow>();
  let nextWindow = 1;
  let created = 0;

  const registry: WindowRegistry = {
    get(label) {
      const win = windows.get(label);
      return win && !win.isDestroyed() ? win : null;
    },
    labelOf(win) {
      for (const [label, candidate] of windows) if (candidate === win) return label;
      return null;
    },
    all() {
      return [...windows].filter(([, win]) => !win.isDestroyed()).map(([label, win]) => ({ label, win }));
    },
    activeDesktopLabel() {
      const desktop = registry.all().filter(({ label }) => isDesktopWindow(label));
      return (desktop.find(({ win }) => win.isFocused()) ?? desktop.find(({ win }) => win.isVisible()))?.label ?? 'main';
    },
    build(label, url) {
      const s = shell();
      const { rt } = s;
      const display = screen.getPrimaryDisplay();
      const dims = mainWindowDimensions(display ?? null);
      const size = { width: Math.round(dims.width), height: Math.round(dims.height) };
      const position = rt.platform.mainWindowPosition(created++, display.workArea, size);
      const win = new BrowserWindow({
        title: rt.brand.name,
        minWidth: Math.round(dims.minWidth),
        minHeight: Math.round(dims.minHeight),
        ...(position ?? {}),
        ...rt.platform.mainWindowOptions(size),
        // The spec sizes are content sizes.
        useContentSize: true,
        show: true,
        webPreferences: sessionWebPreferences(rt.preloadPath),
      });
      windows.set(label, win);
      win.once('closed', () => { if (windows.get(label) === win) windows.delete(label); });
      attachShellWindow(s, win, label);
      if (label === 'main') {
        try {
          rt.platform.installAppMenu({ shell: s });
        } catch (error) {
          s.log('menu', 'cannot install the application menu', error);
        }
      }
      void win.loadURL(url).catch((error) => s.log('window', `cannot load ${url}`, error));
      return win;
    },
    newDesktopWindow() {
      const s = shell();
      const { rt } = s;
      const label = `main-${nextWindow++}`;
      try {
        const cfg = rt.configStore.load();
        const path = startPathForNewWindow({
          provisioned: rt.configStore.isProvisioned(),
          usesLocalServer: cfg.usesLocalServer(),
          hybridLocal: rt.hybridLocal,
          needsInstall: () => rt.localServer.needsInstall(),
          hasToken: rt.session.hasToken(),
        });
        registry.build(label, s.url(path));
      } catch (error) {
        void s.info(fmt(uiStrings.newWindowFailed, { error: errorText(error) }));
      }
    },
    showMain() {
      showWindow(registry.get(registry.activeDesktopLabel()));
    },
    toggleQuickAsk() {
      const s = shell();
      // Without a session the quick-ask SPA is blank: bring up the main window (login card) instead.
      if (!s.rt.session.hasToken()) {
        registry.showMain();
        return;
      }
      const existing = registry.get(QUICKASK);
      if (existing) {
        if (existing.isVisible() && existing.isFocused()) existing.hide();
        else showWindow(existing);
        return;
      }
      const win = new BrowserWindow({
        ...fixedWindowOptions(windowSpecs.quickask, s.rt.brand.name),
        webPreferences: sessionWebPreferences(s.rt.preloadPath),
      });
      windows.set(QUICKASK, win);
      win.once('closed', () => { if (windows.get(QUICKASK) === win) windows.delete(QUICKASK); });
      attachShellWindow(s, win, QUICKASK);
      win.focus();
      void win.loadURL(s.url('/?quickask=1')).catch((error) => s.log('window', 'cannot load quick ask', error));
    },
    openServerConfigIn(label) {
      const win = registry.get(label);
      if (!win) return;
      const target = JSON.stringify(shell().url('/__desktop/server-config'));
      void win.webContents.executeJavaScript(`window.location.assign(${target})`).catch(() => {});
      showWindow(win);
    },
    navigateSessionWindows(url) {
      const home = shell().homeUrl();
      for (const { label, win } of registry.all()) {
        if (!isSessionWindow(label)) continue;
        const destination = label === QUICKASK && url === home ? `${url}?quickask=1` : url;
        void win.webContents.executeJavaScript(`window.location.replace(${JSON.stringify(destination)})`).catch(() => {});
      }
    },
    openCloseConfirm(targetLabel) {
      openCloseConfirm(shell(), targetLabel, windows);
    },
  };
  return registry;
}

/** Error box used before any window exists. */
export function showStartupError(title: string, message: string): void {
  dialog.showErrorBox(title, message);
}

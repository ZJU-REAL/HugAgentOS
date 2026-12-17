// Window labels, the main/quick-ask factories, session navigation, show/focus.
import { BrowserWindow, screen } from 'electron';
import { startPath } from '../navigation/policy.ts';
import { uiStrings, fmt } from '../strings/ui.ts';
import type { Shell, WindowRegistry } from '../app/types.ts';
import { errorText } from '../util/errors.ts';
import { attachShellWindow } from './attach.ts';
import { openCloseConfirm } from './close-confirm.ts';
import { isDesktopWindow, isSessionWindow } from './labels.ts';
import { navigateWindow } from './navigate.ts';
import { mainWindowDimensions } from './sizing.ts';
import { sessionWebPreferences } from './web-prefs.ts';
import { fixedWindowOptions, windowSpecs } from './specs.ts';
import { QUICKASK } from '../constants.ts';

export function showWindow(win: BrowserWindow | null): void {
  if (!win || win.isDestroyed()) return;
  win.show();
  if (win.isMinimized()) win.restore();
  win.focus();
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
      const dims = mainWindowDimensions(display);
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
        webPreferences: sessionWebPreferences(),
      });
      windows.set(label, win);
      win.once('closed', () => { if (windows.get(label) === win) windows.delete(label); });
      attachShellWindow(s, win, label);
      if (label === 'main') {
        try {
          rt.platform.installAppMenu?.(s);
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
        const path = startPath({
          provisioned: rt.provisioned,
          usesLocalServer: rt.config.usesLocalServer(),
          needsInstall: () => rt.hybridLocal && rt.localServer.needsInstall(),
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
        webPreferences: sessionWebPreferences(),
      });
      windows.set(QUICKASK, win);
      win.once('closed', () => { if (windows.get(QUICKASK) === win) windows.delete(QUICKASK); });
      attachShellWindow(s, win, QUICKASK);
      win.focus();
      void win.loadURL(s.url('/?quickask=1')).catch((error) => s.log('window', 'cannot load quick ask', error));
    },
    navigateSessionWindows(url) {
      const s = shell();
      const home = s.homeUrl();
      for (const { label, win } of registry.all()) {
        if (!isSessionWindow(label)) continue;
        if (label === QUICKASK) {
          // Quick ask only shows the signed-in app: it reloads on a new session; shell pages (login, setup) are
          // the main window's, so on session loss it just goes away (toggling it then shows the main window).
          if (url === home) navigateWindow(win, s.url('/?quickask=1'), 'replace').catch((error) => s.log('window', 'cannot load quick ask', error));
          else win.hide();
          continue;
        }
        navigateWindow(win, url, 'replace').catch((error) => s.log('window', `cannot load ${url}`, error));
      }
    },
    openCloseConfirm(targetLabel) {
      openCloseConfirm(shell(), targetLabel, windows);
    },
  };
  return registry;
}

// Commands shared by the macOS menu, the in-window title bar menu (via
// /__desktop/menu), the tray and the proxy's zoom endpoint.
import { dialog } from 'electron';
import type { Shell } from '../app/types.ts';
import { navigateWindow } from '../windows/navigate.ts';
import { showWindow } from '../windows/registry.ts';
import { reloadPage } from '../navigation/unsaved.ts';
import { zoomDelta } from '../windows/zoom-steps.ts';
import { fmt, uiStrings } from '../strings/ui.ts';
import { shellMenuFlags } from './app-menu.ts';

/** Open folder: the picked path goes to the SPA, which may take over; otherwise reload home.
 *  The event name and sessionStorage key are a contract with the SPA: src/frontend/src/constants/events.ts
 *  (DESKTOP_OPEN_PROJECT_FOLDER_EVENT) and src/frontend/src/constants/storage.ts (PENDING_PROJECT_FOLDER_KEY). */
function openFolderScript(folder: string): string {
  const detail = JSON.stringify(folder);
  return `if(window.dispatchEvent(new CustomEvent('hugagent:open-project-folder',{detail:${detail},cancelable:true}))){sessionStorage.setItem('hugagent:pending-project-folder',${detail});window.location.replace('/');}`;
}

/** Show one of the shell's pages in the window; Back returns to where the user was. */
function openIn(shell: Shell, label: string, path: string): void {
  const win = shell.windows.get(label);
  if (!win) return;
  const url = shell.url(path);
  navigateWindow(win, url, 'push').catch((error) => shell.log('window', `cannot load ${url}`, error));
  showWindow(win);
}

export function dispatchForWindow(shell: Shell, id: string, label: string): void {
  const { rt } = shell;
  const delta = zoomDelta(id);
  if (delta !== null) {
    shell.zoom.adjust(delta);
    return;
  }
  switch (id) {
    case 'new_window':
      setImmediate(() => shell.windows.newDesktopWindow());
      return;
    // New chat: full navigation back home (= a fresh conversation).
    case 'new_chat':
      openIn(shell, label, '/');
      return;
    case 'open_folder': {
      if (!shellMenuFlags(rt).localCapable) return;
      void shell.pickFolder(shell.windows.get(label)).then((folder) => {
        const win = shell.windows.get(label);
        if (folder && win) void win.webContents.executeJavaScript(openFolderScript(folder)).catch(() => {});
      });
      return;
    }
    // Pushed like every shell page here: the page's Cancel goes back.
    case 'server_config':
      openIn(shell, label, '/__desktop/server-config');
      return;
    case 'run_mode':
      openIn(shell, label, '/__desktop/init?manage=1');
      return;
    case 'local_server':
      openIn(shell, label, '/__desktop/setup?manage=1');
      return;
    case 'sidebar_layout_apply':
      shell.exit({ relaunch: true });
      return;
    case 'reload': {
      const win = shell.windows.get(label);
      if (win) reloadPage(win);
      return;
    }
    case 'check_update':
      if (rt.update) void rt.update.checkInteractive().catch((error) => shell.log('update', 'check failed', error));
      else shell.log('update', 'update service not running');
      return;
    case 'website':
      // The item exists only when the brand has a website (menuFlags).
      if (rt.brand.websiteUrl) void shell.host.openExternal(rt.brand.websiteUrl);
      return;
    case 'about': {
      const parent = shell.windows.get(label);
      const options = {
        type: 'info' as const,
        title: uiStrings.aboutTitle,
        message: fmt(uiStrings.aboutMessage, { name: rt.brand.name, version: rt.brand.appVersion }),
      };
      void (parent ? dialog.showMessageBox(parent, options) : dialog.showMessageBox(options));
      return;
    }
    case 'show_main':
      shell.windows.showMain();
      return;
    default:
      // Predefined/system items are handled by the OS; unknown ids are ignored.
      return;
  }
}

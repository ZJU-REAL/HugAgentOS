// Commands shared by the macOS menu, the in-window title bar menu (via
// /__desktop/menu), the tray and the proxy's zoom endpoint.
import { app, dialog } from 'electron';
import type { Shell } from '../app/types.ts';
import { showWindow } from '../windows/registry.ts';
import { zoomDelta } from '../windows/zoom-steps.ts';
import { fmt, uiStrings } from '../strings/ui.ts';

/** Every id dispatch() understands (menu actions + tray "show"). */
export const ACTION_IDS = [
  'new_window', 'new_chat', 'open_folder', 'server_config', 'run_mode', 'local_server',
  'sidebar_layout_apply', 'reload', 'zoom_in', 'zoom_out', 'zoom_reset', 'check_update', 'website', 'about', 'show_main',
] as const;

/** Open folder: the picked path goes to the SPA, which may take over; otherwise reload home. */
export function openFolderScript(folder: string): string {
  const detail = JSON.stringify(folder);
  return `if(window.dispatchEvent(new CustomEvent('hugagent:open-project-folder',{detail:${detail},cancelable:true}))){sessionStorage.setItem('hugagent:pending-project-folder',${detail});window.location.replace('/');}`;
}

function replaceIn(shell: Shell, label: string, path: string): void {
  const win = shell.windows.get(label);
  if (!win) return;
  void win.webContents.executeJavaScript(`window.location.replace(${JSON.stringify(shell.url(path))})`).catch(() => {});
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
      replaceIn(shell, label, '/');
      return;
    case 'open_folder': {
      if (rt.configStore.load().provisionMode() === 'cloud_only') return;
      void shell.pickFolder(shell.windows.get(label)).then((folder) => {
        const win = shell.windows.get(label);
        if (folder && win) void win.webContents.executeJavaScript(openFolderScript(folder)).catch(() => {});
      });
      return;
    }
    case 'server_config':
      shell.windows.openServerConfigIn(label);
      return;
    case 'run_mode':
      replaceIn(shell, label, '/__desktop/init?manage=1');
      return;
    case 'local_server':
      replaceIn(shell, label, '/__desktop/setup?manage=1');
      return;
    case 'sidebar_layout_apply':
      shell.exit({ relaunch: true });
      return;
    case 'reload':
      void shell.windows.get(label)?.webContents.executeJavaScript('window.location.reload()').catch(() => {});
      return;
    case 'check_update':
      if (rt.update) void rt.update.checkInteractive().catch((error) => shell.log('update', 'check failed', error));
      else shell.log('update', 'update service not running');
      return;
    case 'website': {
      const target = rt.brand.websiteUrl || rt.config.raw.server_base;
      void shell.host.openExternal(target);
      return;
    }
    case 'about': {
      const parent = shell.windows.get(label);
      const options = {
        type: 'info' as const,
        title: uiStrings.aboutTitle,
        message: fmt(uiStrings.aboutMessage, { name: rt.brand.name, version: rt.brand.appVersion || app.getVersion() }),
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

// The /__desktop/* sentinels. Each returns false (navigation cancelled). Work that touches windows runs on the next tick so it never
// re-enters the navigation callback.
import type { Shell } from '../app/types.ts';
import { provisionModeFromWire } from '../config/provision-mode.ts';
import { navigateWindow } from '../windows/navigate.ts';
import type { Sentinel } from './policy.ts';
import { uiStrings } from '../strings/ui.ts';

function later(fn: () => void | Promise<void>, shell: Shell, scope: string): void {
  setImmediate(() => {
    Promise.resolve().then(fn).catch((error) => shell.log(scope, 'sentinel failed', error));
  });
}

function windowAction(shell: Shell, label: string, action: string): void {
  const win = shell.windows.get(label);
  if (!win) return;
  switch (action) {
    case 'minimize': win.minimize(); break;
    case 'toggle-maximize': if (win.isMaximized()) win.unmaximize(); else win.maximize(); break;
    case 'fullscreen': win.setFullScreen(!win.isFullScreen()); break;
    // Deferred so the CloseRequested handler never nests inside navigation.
    case 'close': setImmediate(() => { if (!win.isDestroyed()) win.close(); }); break;
    case 'quit': shell.exit(); break;
    default: break;
  }
}

export function handleSentinel(shell: Shell, label: string, path: Sentinel, query: URLSearchParams): boolean {
  const { rt } = shell;
  switch (path) {
    case '/__desktop/open-login':
      rt.flows?.startDeviceLogin();
      return false;
    case '/__desktop/cancel-login':
      void rt.flows?.cancelDeviceLogin();
      return false;
    case '/__desktop/save-server': {
      const base = query.get('base') ?? '';
      later(async () => {
        if (base.trim()) {
          try {
            rt.configStore.saveServerBase(base);
          } catch (error) {
            shell.log('config', 'cannot save server.json', error);
            return;
          }
        }
        await shell.info(uiStrings.serverSaved);
        shell.exit({ relaunch: true });
      }, shell, 'config');
      return false;
    }
    case '/__desktop/win':
      windowAction(shell, label, query.get('action') ?? '');
      return false;
    case '/__desktop/menu': {
      const action = query.get('action') ?? '';
      setImmediate(() => shell.dispatch(action, label));
      return false;
    }
    case '/__desktop/activate-local':
      later(() => {
        // Dual is always cloud-primary: never switch the whole session to the local server.
        if (rt.config.provisionMode() === 'dual') {
          shell.log('config', 'ignoring activate-local in dual mode (cloud primary)');
          return;
        }
        rt.configStore.provision('local_only', rt.localServer.serverBase, '');
        shell.exit({ relaunch: true });
      }, shell, 'config');
      return false;
    case '/__desktop/provision':
      if (rt.brand.hybridOnly) {
        // Fixed "local + cloud" with the baked-in cloud base; same window goes to setup, no restart.
        later(async () => {
          rt.configStore.provision('dual', rt.localServer.serverBase, rt.brand.defaultServerBase);
          // rt.config already is this fixed dual config (bootstrap); only the provisioned state changes.
          rt.provisioned = true;
          rt.platform.installAppMenu?.(shell);
          const win = shell.windows.get(label);
          if (win) await navigateWindow(win, shell.url('/__desktop/setup'), 'replace');
        }, shell, 'config');
        return false;
      }
      later(() => {
        const mode = query.get('mode') ?? '';
        const provision = provisionModeFromWire(mode);
        if (!provision) {
          shell.log('config', `unknown provision mode: ${mode}`);
          return;
        }
        rt.configStore.provision(provision, rt.localServer.serverBase, query.get('base') ?? '');
        shell.exit({ relaunch: true });
      }, shell, 'config');
      return false;
    case '/__desktop/open-path': {
      const target = query.get('path');
      if (target && target.trim()) void shell.host.openPath(target);
      return false;
    }
    case '/__desktop/pick-local-folder':
    case '/__desktop/pick-grant-folder': {
      // 与前端契约：事件名对应 src/frontend/src/constants/events.ts 的 DESKTOP_LOCAL_FOLDER_EVENT / DESKTOP_GRANT_FOLDER_EVENT。
      const event = path === '/__desktop/pick-local-folder' ? 'hugagent:local-folder' : 'hugagent:grant-folder';
      later(async () => {
        const picked = await shell.pickFolder(shell.windows.get(label));
        const win = shell.windows.get(label);
        if (!picked || !win) return;
        await win.webContents.executeJavaScript(`window.dispatchEvent(new CustomEvent('${event}',{detail:${JSON.stringify(picked)}}));`);
      }, shell, 'dialog');
      return false;
    }
  }
}

// The /__desktop/* sentinels. Each returns false (navigation cancelled) except
// retry-server, which relaunches. Work that touches windows runs on the next tick so it never
// re-enters the navigation callback.
import type { Shell } from '../app/types.ts';
import { provisionModeOf, type Sentinel } from './policy.ts';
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
    // Electron drags through -webkit-app-region (chrome/drag-regions.ts): nothing to start here.
    case 'drag': break;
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
      rt.flows?.cancelDeviceLogin();
      return false;
    case '/__desktop/connect-server':
      shell.windows.openServerConfigIn(label);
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
    case '/__desktop/retry-server':
      // The app relaunches; the navigation is moot.
      shell.exit({ relaunch: true });
      return false;
    case '/__desktop/activate-local':
      later(() => {
        // Dual is always cloud-primary: never switch the whole session to the local server.
        if (rt.configStore.load().provisionMode() === 'dual') {
          shell.log('config', 'ignoring activate-local in dual mode (cloud primary)');
          return;
        }
        rt.configStore.provision('local_only', rt.localServer.serverBase, '');
        shell.exit({ relaunch: true });
      }, shell, 'config');
      return false;
    case '/__desktop/activate-cloud':
      later(() => {
        const base = rt.configStore.load().cloudBase();
        if (!base.trim()) {
          // No remembered address: fall back to the manual server page.
          shell.windows.openServerConfigIn(label);
          return;
        }
        rt.configStore.saveServerBase(base);
        shell.exit({ relaunch: true });
      }, shell, 'config');
      return false;
    case '/__desktop/provision':
      if (rt.brand.hybridOnly) {
        // Fixed "local + cloud" with the baked-in cloud base; same window goes to setup, no restart.
        later(() => {
          rt.configStore.provision('dual', rt.localServer.serverBase, rt.brand.defaultServerBase);
          void shell.windows.get(label)?.loadURL(shell.url('/__desktop/setup'));
        }, shell, 'config');
        return false;
      }
      later(() => {
        const mode = query.get('mode') ?? '';
        const provision = provisionModeOf(mode);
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

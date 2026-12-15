// Tray: brand tooltip, five items, left click shows the main window, no menu on left click.
import { Menu, Tray } from 'electron';
import type { Shell } from '../app/types.ts';
import { trayMenuTemplate } from './app-menu.ts';

export function buildTray(shell: Shell): Tray {
  const { rt } = shell;
  const tray = new Tray(rt.platform.trayIcon(rt.iconDirs));
  tray.setToolTip(rt.brand.name);
  const menu = Menu.buildFromTemplate(trayMenuTemplate({ brand: rt.brand.name }, {
    show: () => shell.windows.showMain(),
    newChat: () => shell.dispatch('new_chat'),
    checkUpdate: () => shell.dispatch('check_update'),
    // Forget the remembered close action: the next close asks again.
    askClose: () => {
      try { rt.prefs.saveCloseAction(null); } catch (error) { shell.log('prefs', 'cannot clear close_action', error); }
    },
    quit: () => shell.exit(),
  }));
  if (rt.platform.trayMenuMode === 'native') tray.setContextMenu(menu);
  else tray.on('right-click', () => tray.popUpContextMenu(menu));
  tray.on('click', () => shell.windows.showMain());
  return tray;
}

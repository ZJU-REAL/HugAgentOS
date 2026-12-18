// Installs the macOS application menu. Template lives in app-menu.ts (pure).
import { app, Menu } from 'electron';
import type { Shell } from '../app/types.ts';
import { appMenuTemplate, menuFlags } from './app-menu.ts';

export interface AppMenuContext {
  shell: Shell;
}

/** macOS menus are app-wide; rebuilt by refreshMenus(). */
export function installAppMenu(ctx: AppMenuContext): void {
  const { shell } = ctx;
  const { rt } = shell;
  let mode = 'cloud_only';
  try {
    mode = rt.configStore.load().provisionMode();
  } catch (error) {
    shell.log('menu', 'cannot read config for the menu', error);
  }
  app.setAboutPanelOptions({ applicationName: rt.brand.name, applicationVersion: rt.brand.appVersion || app.getVersion() });
  // The quit roles go through before-quit → lifecycle, which stops the local server first.
  const version = rt.brand.appVersion || app.getVersion();
  const template = appMenuTemplate({ brand: rt.brand.name, version, ...menuFlags(rt.brand.hybridOnly, mode) }, (id) => shell.dispatch(id));
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

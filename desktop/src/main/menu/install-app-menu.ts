// Installs the macOS application menu. Template lives in app-menu.ts (pure).
import { app, Menu } from 'electron';
import type { Shell } from '../app/types.ts';
import { appMenuTemplate, shellMenuFlags } from './app-menu.ts';

/** Also called again when the hybrid-only first run is provisioned without a relaunch. */
export function installAppMenu(shell: Shell): void {
  const { rt } = shell;
  app.setAboutPanelOptions({ applicationName: rt.brand.name, applicationVersion: rt.brand.appVersion });
  // The quit roles go through before-quit → lifecycle, which stops the local server first.
  const template = appMenuTemplate({ brand: rt.brand.name, ...shellMenuFlags(rt) }, (id) => shell.dispatch(id));
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

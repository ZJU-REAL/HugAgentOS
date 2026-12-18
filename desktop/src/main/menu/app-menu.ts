// Application and tray menu templates (test/parity records the items,
// order, ids and accelerators users know). Pure: only type imports from electron, so test/parity can import it under plain Node.
import type { MenuItemConstructorOptions } from 'electron';
import type { ShellRuntime } from '../app/types.ts';
import type { ProvisionMode } from '../contracts/index.ts';
import { fmt, uiStrings } from '../strings/ui.ts';

export interface MenuFlags {
  /** Hybrid-only bundle or dual provision: no run-mode / local-server entries. */
  hybrid: boolean;
  /** A provisioned local or dual client can open a local folder. */
  localCapable: boolean;
  /** The brand has a website (JX_BRAND_WEBSITE_URL): Help → Visit Website. */
  website: boolean;
}

/** `provisionMode` null: no run mode is chosen yet (first-run page). */
export function menuFlags(hybridOnly: boolean, provisionMode: ProvisionMode | null, websiteUrl: string): MenuFlags {
  return {
    hybrid: hybridOnly || provisionMode === 'dual',
    localCapable: provisionMode !== null && provisionMode !== 'cloud_only',
    website: websiteUrl !== '',
  };
}

/** The menu flags of the running shell, from its startup config. */
export function shellMenuFlags(rt: Pick<ShellRuntime, 'brand' | 'config' | 'provisioned'>): MenuFlags {
  return menuFlags(rt.brand.hybridOnly, rt.provisioned ? rt.config.provisionMode() : null, rt.brand.websiteUrl);
}

/** In-window (Windows/Linux) title bar entries these flags hide; menu.js removes them by `data-act`. */
export function hiddenTitlebarActions(flags: MenuFlags): string[] {
  return [
    // Hybrid has no other run mode and no server or local-service choice.
    ...(flags.hybrid ? ['run_mode', 'server_config', 'local_server'] : []),
    ...(flags.localCapable ? [] : ['open_folder']),
    ...(flags.website ? [] : ['website']),
  ];
}

export interface AppMenuTemplateContext extends MenuFlags {
  brand: string;
}

/** macOS application menu. `click` receives the menu action id. */
export function appMenuTemplate(ctx: AppMenuTemplateContext, click: (id: string) => void = () => {}): MenuItemConstructorOptions[] {
  const name = ctx.brand;
  const flags: MenuFlags = { hybrid: ctx.hybrid, localCapable: ctx.localCapable, website: ctx.website };
  const m = uiStrings.menu;
  const p = uiStrings.macPredefined;
  const item = (id: string, label: string, accelerator?: string): MenuItemConstructorOptions => ({ id, label, ...(accelerator ? { accelerator } : {}), click: () => click(id) });
  const sep: MenuItemConstructorOptions = { type: 'separator' };

  const file: MenuItemConstructorOptions[] = [item('new_window', m.newWindow, 'CmdOrCtrl+Shift+N'), item('new_chat', m.newChat)];
  if (!flags.hybrid) file.push(item('run_mode', m.runMode));
  if (flags.localCapable) file.push(item('open_folder', m.openFolder));
  if (!flags.hybrid) file.push(item('local_server', m.localServer));
  file.push(sep, { role: 'quit', label: fmt(p.quit, { name }) });

  const menus: MenuItemConstructorOptions[] = [
    {
      label: name,
      submenu: [
        { role: 'about', label: fmt(p.about, { name }) },
        sep,
        item('server_config', m.settings),
        item('check_update', m.checkUpdate),
        sep,
        { role: 'services', label: p.services },
        sep,
        { role: 'hide', label: fmt(p.hide, { name }) },
        { role: 'hideOthers', label: p.hideOthers },
        { role: 'unhide', label: p.showAll },
        sep,
        { role: 'quit', label: fmt(p.quit, { name }) },
      ],
    },
    { label: m.file, submenu: file },
    {
      label: m.edit,
      submenu: [
        { role: 'undo', label: p.undo },
        { role: 'redo', label: p.redo },
        sep,
        { role: 'cut', label: p.cut },
        { role: 'copy', label: p.copy },
        { role: 'paste', label: p.paste },
        { role: 'selectAll', label: p.selectAll },
      ],
    },
    {
      label: m.view,
      submenu: [
        item('reload', m.reload),
        sep,
        item('zoom_in', m.zoomIn, 'CmdOrCtrl+Plus'),
        item('zoom_out', m.zoomOut, 'CmdOrCtrl+-'),
        item('zoom_reset', m.zoomReset, 'CmdOrCtrl+0'),
        sep,
        { role: 'togglefullscreen', label: p.fullscreen },
      ],
    },
    { label: m.window, submenu: [{ role: 'minimize', label: p.minimize }, { role: 'zoom', label: p.maximize }] },
  ];
  // Help holds only the website item: without a website there is no Help menu.
  if (flags.website) menus.push({ label: m.help, submenu: [item('website', m.website)] });
  return menus;
}


export interface TrayActions {
  show(): void;
  newChat(): void;
  checkUpdate(): void;
  askClose(): void;
  quit(): void;
}

/** Tray menu: five items with `tray_*` action ids. */
export function trayMenuTemplate(_ctx: { brand: string }, actions?: TrayActions): MenuItemConstructorOptions[] {
  const t = uiStrings.tray;
  const on = (fn?: () => void) => (fn ? { click: () => fn() } : {});
  return [
    { id: 'show', label: t.show, ...on(actions?.show) },
    { id: 'tray_new_chat', label: t.newChat, ...on(actions?.newChat) },
    { id: 'tray_check_update', label: t.checkUpdate, ...on(actions?.checkUpdate) },
    { id: 'ask_close', label: t.askClose, ...on(actions?.askClose) },
    { id: 'quit', label: t.quit, ...on(actions?.quit) },
  ];
}

// Application and tray menu templates, unchanged from 1.0.x item for item (order, ids,
// accelerators). Pure: only type imports from electron, so test/parity can import it under plain Node.
import type { MenuItemConstructorOptions } from 'electron';
import { fmt, uiStrings } from '../strings/ui.ts';

export interface MenuFlags {
  /** Hybrid-only bundle or dual provision: no run-mode / local-server entries. */
  hybrid: boolean;
  /** Anything but cloud-only can open a local folder. */
  localCapable: boolean;
}

export function menuFlags(hybridOnly: boolean, provisionMode: string): MenuFlags {
  return { hybrid: hybridOnly || provisionMode === 'dual', localCapable: provisionMode !== 'cloud_only' };
}

export interface AppMenuTemplateContext extends MenuFlags {
  brand: string;
  version?: string;
}

/** macOS application menu. `click` receives the menu action id. */
export function appMenuTemplate(ctx: AppMenuTemplateContext, click: (id: string) => void = () => {}): MenuItemConstructorOptions[] {
  const name = ctx.brand;
  const flags: MenuFlags = { hybrid: ctx.hybrid, localCapable: ctx.localCapable };
  const m = uiStrings.menu;
  const p = uiStrings.macPredefined;
  const item = (id: string, label: string, accelerator?: string): MenuItemConstructorOptions => ({ id, label, ...(accelerator ? { accelerator } : {}), click: () => click(id) });
  const sep: MenuItemConstructorOptions = { type: 'separator' };

  const file: MenuItemConstructorOptions[] = [item('new_window', m.newWindow, 'CmdOrCtrl+Shift+N'), item('new_chat', m.newChat)];
  if (!flags.hybrid) file.push(item('run_mode', m.runMode));
  if (flags.localCapable) file.push(item('open_folder', m.openFolder));
  if (!flags.hybrid) file.push(item('local_server', m.localServer));
  file.push(sep, { role: 'quit', label: fmt(p.quit, { name }) });

  return [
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
    { label: m.help, submenu: [item('website', m.website)] },
  ];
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

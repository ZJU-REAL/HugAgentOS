// Menu structure against menus.baseline.json (the 1.0.5 desktop shell).
//
// Reads the data the shell exports:
//   src/main/menu/app-menu.ts
//     appMenuTemplate(ctx)   macOS application menu, ctx = { hybrid, localCapable, website, brand, version }
//     trayMenuTemplate(ctx)  tray menu, ctx = { brand }
//   Items carry `id` = the menu action id (server_config, new_window, zoom_in, …) or a `role`.
// The Windows in-window menu is desktop/shared/chrome/menu.html served verbatim; it is compared to the
// baseline directly, so an edit to the shared file shows up here.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { appMenuTemplate, trayMenuTemplate } from '../../src/main/menu/app-menu.ts';
import { loadChromeAssets, titlebarBlock } from '../../src/main/proxy/chrome.ts';
import { menuDictionary } from './baseline-tools.ts';
import { baseline, desktopDir } from './helpers.ts';

interface Item { id?: string; label?: string; accelerator?: string | null; role?: string; type?: string; when?: string; submenu?: Item[] }
interface Menus {
  macos: { conditions: Record<string, string>; menus: { label: string; when?: string; items: Item[] }[] };
  tray: { tooltip: string | null; showMenuOnLeftClick: boolean; items: { id: string; label: string }[] };
  windows: {
    groups: { id: string; label: string; items: Record<string, unknown>[] }[];
    hybridOnlyRemovedActions: string[];
    i18n: Record<string, Record<string, string>>;
    controls: string[];
  };
}
const recorded = baseline<Menus>('menus.baseline.json');
const BRAND = 'HugAgentOS';
const VERSION = '1.0.5';

/** Electron accepts several spellings for the same accelerator; compare one canonical form. */
function accel(value: string | null | undefined): string | null {
  if (!value) return null;
  return value.replace(/CommandOrControl/g, 'CmdOrCtrl').replace(/\+=$/, '+Plus').replace(/\+\+$/, '+Plus');
}
const ROLE_ALIASES: Record<string, string> = { hideothers: 'hideOthers', selectall: 'selectAll', unhide: 'unhide', togglefullscreen: 'togglefullscreen', zoom: 'zoom' };
const role = (r: string) => ROLE_ALIASES[r.toLowerCase()] ?? r;

/** One comparable line per item: separators, roles, or id/label/accelerator. */
function describe(item: Item): string {
  if (item.type === 'separator') return '---';
  if (item.role && !item.id) return `role:${role(item.role)}`;
  return `${item.id ?? '?'}|${(item.label ?? '').replace('{brand}', BRAND)}|${accel(item.accelerator) ?? ''}`;
}

function expectedMac(ctx: { hybrid: boolean; localCapable: boolean; website: boolean }) {
  const holds = (when?: string) => {
    if (!when) return true;
    const negate = when.startsWith('!');
    const key = when.replace(/^!/, '');
    const value = key === 'hybrid' ? ctx.hybrid : key === 'local_capable' ? ctx.localCapable : key === 'website' ? ctx.website : undefined;
    if (value === undefined) throw new Error(`unknown menu condition ${when}`);
    return negate ? !value : value;
  };
  return recorded.macos.menus.filter((m) => holds(m.when)).map((m) => ({
    label: m.label.replace('{brand}', BRAND),
    items: m.items.filter((i) => holds(i.when)).map(describe),
  }));
}

function actualMenu(list: Item[]): { label: string; items: string[] }[] {
  return list.map((m) => ({ label: m.label ?? (m.role === 'appMenu' ? BRAND : ''), items: (m.submenu ?? []).map(describe) }));
}

test('baseline macOS menu has the six baseline submenus', () => {
  assert.deepEqual(recorded.macos.menus.map((m) => m.label), ['{brand}', '文件', '编辑', '显示', '窗口', '帮助']);
  assert.deepEqual(recorded.tray.items.map((i) => i.label), ['显示主窗口', '新建对话', '检查更新…', '关闭时重新询问', '退出']);
});

test('macOS application menu matches the baseline for every provisioning shape', async (t) => {
  const shapes = [
    { name: 'local or cloud, not hybrid', hybrid: false, localCapable: true, website: true },
    { name: 'cloud only', hybrid: false, localCapable: false, website: true },
    { name: 'dual / hybrid-only build', hybrid: true, localCapable: true, website: true },
    { name: 'brand without a website: no Help menu', hybrid: false, localCapable: true, website: false },
  ];
  for (const shape of shapes) {
    await t.test(shape.name, () => {
      const ctx = { hybrid: shape.hybrid, localCapable: shape.localCapable, website: shape.website, brand: BRAND, version: VERSION };
      const actual = actualMenu(appMenuTemplate(ctx) as Item[]);
      assert.deepEqual(actual, expectedMac(shape));
    });
  }
});

test('tray menu matches the baseline', () => {
  const items = (trayMenuTemplate({ brand: BRAND }) as Item[]).filter((i) => i.type !== 'separator');
  assert.deepEqual(items.map((i) => i.label), recorded.tray.items.map((i) => i.label));
  assert.equal(recorded.tray.showMenuOnLeftClick, false);
});

test('Windows in-window menu (shared/chrome/menu.html) is unchanged', () => {
  const html = readFileSync(join(desktopDir, 'shared', 'chrome', 'menu.html'), 'utf8');
  for (const group of recorded.windows.groups) {
    assert.ok(html.includes(`data-menu="${group.id}"`), `menu group ${group.id} missing`);
    let cursor = html.indexOf(`data-menu="${group.id}"`);
    for (const item of group.items) {
      if (item.type === 'separator') continue;
      const marker = `data-${String(item.kind)}="${String(item.action)}"><span data-i18n="${String(item.i18n)}">${String(item.label)}</span>`;
      const at = html.indexOf(marker, cursor);
      assert.ok(at > 0, `${group.id}: item ${String(item.action)} missing or out of order`);
      if (item.shortcut) assert.ok(html.slice(at, at + marker.length + 80).includes(`>${String(item.shortcut)}</span>`), `${String(item.action)} shortcut`);
      cursor = at;
    }
  }
  const js = readFileSync(join(desktopDir, 'shared', 'chrome', 'menu.js'), 'utf8');
  assert.deepEqual(Object.fromEntries(menuDictionary(js, 'en')), recorded.windows.i18n.en);
  assert.deepEqual(Object.fromEntries(menuDictionary(js, 'zh-CN')), recorded.windows.i18n['zh-CN']);
});

test('hybrid-only builds drop the same in-window menu entries', () => {
  // The title bar lists the entries the flags hide; menu.js removes each listed `data-act`.
  const assets = loadChromeAssets(join(desktopDir, 'shared'));
  const hide = /data-hide="([^"]*)"/.exec(titlebarBlock(assets, false, { hybrid: true, localCapable: true, website: true }));
  assert.ok(hide, 'a hybrid title bar lists no hidden entries');
  assert.deepEqual(hide[1]!.split(' '), recorded.windows.hybridOnlyRemovedActions);
  assert.ok(!/<header[^>]*data-hide/.test(titlebarBlock(assets, false, { hybrid: false, localCapable: true, website: true })));
  assert.ok(assets.menuJs.includes(`bar.querySelector('[data-act="'+action+'"]')`), 'menu.js does not remove the listed entries');
});

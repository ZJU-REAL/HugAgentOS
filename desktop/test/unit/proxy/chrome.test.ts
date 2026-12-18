// Title bar chrome and its injection into served pages.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  MAC_OFFSET_PAGE,
  MAC_OFFSET_SPA,
  OVERLAY_OFFSET,
  TB_OFFSET_PAGE,
  TB_OFFSET_SPA,
  injectAfterBody,
  loadChromeAssets,
  macTitlebarBlock,
  platformTitlebarBlock,
  titlebarBlock,
} from '../../../src/main/proxy/chrome.ts';
import { BRAND, SHARED_DIR } from './helpers.ts';

const assets = loadChromeAssets(SHARED_DIR);

test('windows titlebar has compact localized menus without a context tab', () => {
  assert.ok(assets.menuHtml.includes('data-act="new_window"'));
  assert.ok(assets.menuJs.includes("new_window:'新建窗口'"));
  assert.ok(assets.menuJs.includes("new_window:'New Window'"));
  assert.ok(assets.menuJs.includes("event.shiftKey?'new_window':'new_chat'"));
  const block = titlebarBlock(assets, true, { hybrid: false, localCapable: true, website: true });
  assert.ok(!block.includes('tb-logo'));
  if (BRAND.loginLogoUrl !== null) assert.ok(!block.includes(BRAND.loginLogoUrl));
  assert.ok(!block.includes(`>${BRAND.name}<`));
  assert.ok(!block.includes('history.back()'));
  for (const label of ['>文件<', '>编辑<', '>视图<', '>帮助<']) assert.ok(block.includes(label));
  for (const key of ['file', 'edit', 'view', 'help']) assert.ok(block.includes(`data-i18n="${key}"`));
  assert.ok(block.includes("localStorage.getItem('jx_lang')"));
  assert.ok(block.includes("file:'File',edit:'Edit',view:'View',help:'Help'"));
  for (const action of ['new_chat', 'run_mode', 'server_config', 'local_server', 'reload', 'check_update', 'website', 'about']) {
    assert.ok(block.includes(`data-act="${action}"`), action);
  }
  for (const action of ['undo', 'redo', 'cut', 'copy', 'paste', 'selectAll']) assert.ok(block.includes(`data-edit="${action}"`));
  assert.equal(assets.menuHtml.split('class="tb-menuGroup"').length - 1, 4);
  assert.ok(block.includes('aria-haspopup="menu"'));
  assert.ok(block.includes('aria-expanded="false"'));
  assert.ok(block.includes('role="menuitem"'));
  assert.ok(block.includes("event.ctrlKey&&!event.altKey&&key==='n'"));
  assert.ok(block.includes("event.key==='F11'"));
  assert.ok(block.includes("event.key==='ArrowDown'"));
  assert.ok(block.includes('inset:0 0 auto 0;height:var(--hugagent-desktop-titlebar-height,32px)'));
  assert.ok(block.includes('--hugagent-desktop-titlebar-height:32px'));
  assert.ok(!block.includes('class="tb-sidebarZone"'));
  assert.ok(!block.includes('ResizeObserver'));
  assert.ok(!block.includes('subtree:true'));
  assert.ok(block.includes('background-color:var(--module-rail-bg,var(--color-bg-layout))'));
  assert.ok(block.includes('body{box-sizing:border-box!important;padding-top:0!important}'));
  assert.ok(block.includes('padding-top:var(--hugagent-desktop-titlebar-height)'));
  assert.ok(block.includes('background-attachment:fixed'));
  assert.ok(!block.includes('border-bottom:1px'));
  assert.ok(block.includes('.tb-item:hover,#hugagent-titlebar .tb-item:focus-visible{background:var(--color-fill-hover)'));
  assert.ok(!block.includes('--color-primary-light'));
  assert.ok(block.indexOf('<nav class="tb-menu"') < block.indexOf('class="tb-controls"'));
  assert.ok(block.includes('data-win="minimize"'));
  assert.ok(block.includes('data-win="close"'));
});

test('mac titlebar steps aside for the app\'s title row', () => {
  const block = macTitlebarBlock(assets, true);
  assert.ok(block.includes('hugagent-mac-titlebar'));
  assert.ok(block.includes("dataset.desktopPlatform='macos'"));
  assert.ok(block.includes(':root{--hugagent-desktop-titlebar-height:28px}'));
  assert.ok(block.includes(':root[data-desktop-titlebar]{--hugagent-desktop-titlebar-height:0px}'));
  assert.ok(block.includes(':root[data-desktop-titlebar] #hugagent-mac-titlebar{display:none}'));
  assert.ok(block.includes('height:var(--hugagent-desktop-titlebar-height)'));
  assert.ok(block.includes('background-color:var(--module-rail-bg,var(--color-bg-layout))'));
  assert.ok(!block.includes('data-act='));
  assert.ok(!block.includes('data-win="minimize"'));
  assert.ok(!block.includes('tb-menuLabel'));
  assert.ok(macTitlebarBlock(assets, false).includes('padding-top:40px!important'));
});

test('the shell title bars carry their own drag regions; their controls and open menus stay clickable', () => {
  // Parse "selector{declarations}" pairs (comments removed) and find the app-region each selector gets.
  const rules = (css: string): [string, string][] => [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map((m) => [m[1]!.trim(), m[2]!]);
  const region = (css: string, selector: string): string | undefined =>
    rules(css).find(([sel, body]) => sel === selector && body.includes('-webkit-app-region'))?.[1].match(/-webkit-app-region:([\w-]+)/)?.[1];
  assert.equal(region(assets.menuCss, '#hugagent-titlebar'), 'drag');
  const noDrag = rules(assets.menuCss).find(([, body]) => body.includes('-webkit-app-region:no-drag'))?.[0] ?? '';
  for (const control of ['button', '[role=menuitem]', '.tb-drop']) assert.ok(noDrag.includes(control), control);
  assert.ok(noDrag.includes('#hugagent-titlebar .tb-drop *'));
  assert.equal(region(assets.macCss, '#hugagent-mac-titlebar'), 'drag');
  // Shell pages and the SPA both get the bar's CSS; quick ask removes the whole style element (menu.js / mac.js).
  for (const block of [platformTitlebarBlock(assets, 'windows', true, { hybrid: false, localCapable: true, website: true }), macTitlebarBlock(assets, false)]) {
    assert.ok(block.includes('-webkit-app-region:drag'));
  }
});

test('injected shell styles carry no hardcoded colors', () => {
  for (const css of [OVERLAY_OFFSET, MAC_OFFSET_SPA, MAC_OFFSET_PAGE, TB_OFFSET_SPA, TB_OFFSET_PAGE, assets.workspaceCss]) {
    assert.ok(!css.includes('#'), css);
  }
  const offenders = assets.menuCss
    .split('\n')
    .filter((line) => line.includes('#') && !line.startsWith('#hugagent-titlebar'))
    .filter((line) => !line.includes('dark-ok'))
    .filter((line) => !line.includes('.tb-windowButton.close:hover'));
  assert.deepEqual(offenders, []);
});

test('desktop titlebar offsets fixed feedback overlays', () => {
  for (const block of [
    titlebarBlock(assets, true, { hybrid: false, localCapable: true, website: true }),
    titlebarBlock(assets, false, { hybrid: false, localCapable: true, website: true }),
    macTitlebarBlock(assets, true),
    macTitlebarBlock(assets, false),
  ]) {
    assert.ok(block.includes('.ant-message{top:calc(var(--hugagent-desktop-titlebar-height) + 8px)!important}'));
    assert.ok(block.includes('.ant-notification-top,.ant-notification-topLeft,.ant-notification-topRight'));
  }
});

test('the titlebar lists the entries the menu flags hide, and menu.js removes them', () => {
  for (const spa of [true, false]) {
    const hybrid = platformTitlebarBlock(assets, 'windows', spa, { hybrid: true, localCapable: true, website: true });
    assert.ok(hybrid.includes('<header id="hugagent-titlebar" data-height="32" data-hide="run_mode server_config local_server">'));
    // The served menu itself is the same in every build.
    assert.ok(hybrid.includes(assets.menuHtml));
    assert.ok(platformTitlebarBlock(assets, 'windows', spa, { hybrid: false, localCapable: false, website: false }).includes('data-hide="open_folder website"'));
    assert.ok(platformTitlebarBlock(assets, 'windows', spa, { hybrid: false, localCapable: true, website: true }).includes('<header id="hugagent-titlebar" data-height="32">'));
  }
  assert.ok(assets.menuJs.includes("(bar.dataset.hide||'').split(' ')"));
});

test('offsets follow the title bar heights', () => {
  assert.equal(TB_OFFSET_PAGE, ':root{--hugagent-desktop-titlebar-height:32px}body{box-sizing:border-box!important;padding-top:32px!important}');
  assert.equal(TB_OFFSET_SPA, ':root{--hugagent-desktop-titlebar-height:32px}body{box-sizing:border-box!important;padding-top:0!important}');
  assert.equal(MAC_OFFSET_PAGE, ':root{--hugagent-desktop-titlebar-height:40px}body{box-sizing:border-box!important;padding-top:40px!important}');
  assert.equal(
    MAC_OFFSET_SPA,
    ':root{--hugagent-desktop-titlebar-height:28px}:root[data-desktop-titlebar]{--hugagent-desktop-titlebar-height:0px}body{box-sizing:border-box!important;padding-top:0!important}',
  );
});

test('platform block picks the variant and the SPA/page offsets', () => {
  assert.equal(platformTitlebarBlock(assets, 'mac', true, { hybrid: false, localCapable: true, website: true }), macTitlebarBlock(assets, true));
  assert.equal(platformTitlebarBlock(assets, 'mac', false, { hybrid: false, localCapable: true, website: true }), macTitlebarBlock(assets, false));
  assert.equal(platformTitlebarBlock(assets, 'windows', true, { hybrid: false, localCapable: true, website: true }), titlebarBlock(assets, true, { hybrid: false, localCapable: true, website: true }));
  assert.equal(platformTitlebarBlock(assets, 'windows', false, { hybrid: false, localCapable: true, website: true }), titlebarBlock(assets, false, { hybrid: false, localCapable: true, website: true }));
  // Workspace CSS only goes into the SPA.
  assert.ok(platformTitlebarBlock(assets, 'windows', true, { hybrid: false, localCapable: true, website: true }).includes(assets.workspaceCss));
  assert.ok(!platformTitlebarBlock(assets, 'windows', false, { hybrid: false, localCapable: true, website: true }).includes(assets.workspaceCss));
});

test('titlebar is injected before page content', () => {
  assert.equal(
    injectAfterBody('<html><body><main>content</main></body></html>', '<header>titlebar</header>'),
    '<html><body><header>titlebar</header><main>content</main></body></html>',
  );
});

test('titlebar is injected inside body with attributes', () => {
  assert.equal(
    injectAfterBody('<!doctype html><html><body class="platform-macos"><main>content</main></body></html>', '<header>titlebar</header>'),
    '<!doctype html><html><body class="platform-macos"><header>titlebar</header><main>content</main></body></html>',
  );
});

test('a document without body gets the block in front', () => {
  assert.equal(injectAfterBody('<p>x</p>', '<b>', ), '<b><p>x</p>');
});

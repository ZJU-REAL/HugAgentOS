// Shell page templates and their placeholder replacement.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Brand } from '../../../src/main/contracts/index.ts';
import { menuFlags } from '../../../src/main/menu/app-menu.ts';
import { loadChromeAssets, platformTitlebarBlock } from '../../../src/main/proxy/chrome.ts';
import {
  DEFAULT_BRAND_MARK,
  brandMark,
  closeConfirmPage,
  fixedInitPage,
  htmlEscape,
  initPage,
  loadPageTemplates,
  loginPage,
  renderShellPages,
  serverConfigPage,
  setupPage,
  shellPage,
  type PageContext,
} from '../../../src/main/proxy/pages.ts';
import { BRAND, SHARED_DIR } from './helpers.ts';

const T = loadPageTemplates(SHARED_DIR);
const chrome = loadChromeAssets(SHARED_DIR);

function ctx(patch: Partial<PageContext> = {}, brand: Partial<Brand> = {}): PageContext {
  const fullBrand = { ...BRAND, ...brand };
  return {
    templates: T,
    brand: fullBrand,
    pageChrome: platformTitlebarBlock(chrome, 'mac', false, menuFlags(fullBrand.hybridOnly, 'cloud_only', fullBrand.websiteUrl)),
    platformName: 'macos',
    serverBase: 'https://cloud.example',
    activeLocal: false,
    provisionMode: 'cloud_only',
    initModePrefill: 'cloud_only',
    cloudServerBase: '',
    localSupported: true,
    ...patch,
  };
}

test('every shell page boots and defines both themes', () => {
  for (const [name, html] of [
    ['login', T.login], ['init', T.init], ['init-fixed', T.initFixed], ['setup', T.setup],
    ['close-confirm', T.closeConfirm], ['server-config', T.serverConfig],
  ] as const) {
    assert.ok(html.includes('__SHELL_CSS__'), `${name} does not use the shared style`);
    const booted = shellPage(html, T, BRAND);
    assert.ok(booted.includes(':root[data-theme="dark"]'), `${name} lacks the dark block`);
    assert.ok(!booted.includes('__SHELL_CSS__') && !booted.includes('__BRAND_MARK__'), name);
    assert.ok(booted.includes(BRAND.themeStorageKey), `${name} has no theme boot`);
    assert.ok(booted.indexOf(BRAND.themeStorageKey) < booted.indexOf('<style'), `${name} boots the theme after its styles`);
    assert.ok(!html.includes('prefers-color-scheme') && !T.shellCss.includes('prefers-color-scheme'), name);
  }
});

test('setup install starts in place before switching modes', () => {
  assert.ok(T.setup.includes("fetch('/__desktop/setup/install'"));
  assert.ok(T.setup.includes('从零开始安装'));
  assert.ok(!T.setup.includes('if(!activeLocal){ activateLocal(); return; }'));
});

test('setup dual mode never switches login target to local', () => {
  assert.ok(T.setup.includes('var dual = __HYBRID_DUAL__;'));
  assert.ok(T.setup.includes("if(activeLocal||dual){location.replace('/');}"));
  assert.ok(T.setup.includes('本机服务已就绪，正在返回…'));
});

test('setup mac copy and single primary action are present', () => {
  assert.ok(T.setup.includes('在这台 Mac 上开始使用'));
  assert.equal(T.setup.split('id="install"').length - 1, 1);
  assert.ok(!T.setup.includes('class="choices"'));
  assert.ok(!T.setup.includes('border-top:1px solid'));
  assert.ok(T.setup.includes('prefers-reduced-motion:reduce'));
  assert.ok(T.shellCss.includes('transform:scale(.97)'));
  assert.ok(T.shellCss.includes('prefers-reduced-motion:reduce'));
  assert.ok(T.shellCss.includes('prefers-contrast:more'));
  assert.ok(T.setup.includes('安装或修复本机服务'));
  assert.ok(T.setup.includes('改用云端模式'));
  assert.ok(T.setup.includes('var hybridOnly = __HYBRID_ONLY__;'));
});

test('init page offers three modes and a conditional cloud field', () => {
  assert.ok(!T.init.includes('<select'));
  assert.equal(T.init.split('type="radio" name="mode"').length - 1, 3);
  for (const value of ['local', 'cloud', 'dual']) assert.ok(T.init.includes(`value="${value}"`));
  assert.ok(T.init.includes('id="base"'));
  assert.ok(T.init.includes('needsCloud'));
  assert.ok(T.init.includes('/__desktop/provision?mode='));
  for (const placeholder of ['__CURRENT_MODE__', '__CLOUD_BASE__', '__LOCAL_SUPPORTED__']) assert.ok(T.init.includes(placeholder));
  assert.ok(T.init.includes("get('manage') === '1'"));
  assert.ok(T.init.includes('切换并重启'));
});

test('fixed init page asks nothing and only confirms', () => {
  assert.ok(!T.initFixed.includes('<select'));
  assert.ok(!T.initFixed.includes('id="base"'));
  assert.ok(!T.initFixed.includes('value="cloud"'));
  assert.ok(T.initFixed.includes("'/__desktop/provision'"));
  assert.ok(!T.initFixed.includes('/__desktop/provision?'));
  assert.ok(T.initFixed.includes('__LOCAL_SUPPORTED__'));
});

test('initialization pages share the same static layout', () => {
  for (const [name, html] of [['init-fixed', T.initFixed], ['setup', T.setup]] as const) {
    assert.ok(html.includes('__BRAND_MARK__'), name);
    assert.ok(!html.includes('class="orbit"'), name);
    assert.ok(!html.includes('class="halo"'), name);
  }
  assert.ok(T.setup.includes('class="pbar progress"'));
  assert.ok(T.shellCss.includes('.pbar{height:4px'));
});

test('custom brand builds keep their own logo', () => {
  assert.equal(brandMark(BRAND), DEFAULT_BRAND_MARK);
  assert.ok(DEFAULT_BRAND_MARK.startsWith('<span class="logo"'));
  const custom = brandMark({ ...BRAND, name: 'Acme', loginLogoUrl: '/acme".png' });
  assert.equal(custom, '<img class="logo" src="/acme&quot;.png" alt="Acme" onerror="this.style.visibility=\'hidden\'" />');
});

test('setup page auto-starts only for local or dual', () => {
  assert.ok(T.setup.includes('autoStartAttempted'));
  assert.ok(T.setup.includes('!autoStartAttempted&&(activeLocal||dual)'));
  assert.ok(T.setup.includes('await installLocal();return;'));
});

test('rendered pages leave no placeholders and carry the platform and brand', () => {
  const rendered = {
    login: loginPage(ctx()),
    init: initPage(ctx()),
    fixed: fixedInitPage(ctx()),
    setup: setupPage(ctx({ provisionMode: 'dual', activeLocal: true })),
    server: serverConfigPage(ctx({ serverBase: 'https://a.example/?q="x"' })),
    close: closeConfirmPage(ctx()),
  };
  for (const [name, html] of Object.entries(rendered)) {
    assert.ok(!/__(SHELL_CSS|BRAND_NAME|BRAND_MARK|PLATFORM|LOCAL_SUPPORTED|CURRENT_BASE|CURRENT_MODE|CLOUD_BASE|ACTIVE_LOCAL|HYBRID_DUAL|HYBRID_ONLY|TAGLINE|THEME_STORAGE_KEY)__/.test(html), name);
  }
  assert.ok(rendered.setup.includes('var dual = true;'));
  assert.ok(rendered.setup.includes('var hybridOnly = false;'));
  assert.ok(rendered.server.includes(htmlEscape('https://a.example/?q="x"')));
  // Shell pages in the main window carry the page titlebar; the close-confirm window does not.
  assert.ok(rendered.login.includes('hugagent-mac-titlebar'));
  assert.ok(rendered.login.includes('padding-top:40px!important'));
  assert.ok(!rendered.close.includes('hugagent-mac-titlebar'));
  assert.ok(rendered.fixed.includes(BRAND.tagline));
  // The default build renders the product name the 1.0.5 templates carried.
  assert.ok(rendered.login.includes('<title>登录 · HugAgentOS</title>'));
  assert.ok(rendered.login.includes('<h1 id="idle-title">HugAgentOS</h1>'));
  assert.ok(rendered.close.includes('<h1>关闭 HugAgentOS？</h1>'));
});

test('a branded build names itself on every page, escaped', () => {
  const branded = ctx({}, { name: 'A<b>', productName: 'A<b>OS' });
  for (const [name, html] of Object.entries(renderShellPages(branded))) {
    assert.ok(!html.includes('HugAgentOS') && html.includes('A&lt;b&gt;'), name);
  }
});

test('init page prefills the configured cloud base and never the current (local) base', () => {
  assert.ok(initPage(ctx({ cloudServerBase: 'https://remembered.example' })).includes('value="https://remembered.example"'));
  const local = initPage(ctx({ serverBase: 'http://127.0.0.1:32101', cloudServerBase: '' }));
  assert.ok(!local.includes('http://127.0.0.1:32101'));
});

test('hybrid-only builds serve the fixed init page and a brand-replaced name', () => {
  const html = initPage(ctx({}, { hybridOnly: true, name: 'Acme' }));
  assert.equal(html, fixedInitPage(ctx({}, { hybridOnly: true, name: 'Acme' })));
  assert.ok(!html.includes('type="radio" name="mode"'));
});

test('__PLATFORM__ follows the platform name (windows install copy differs from mac)', () => {
  const template = T.setup.replaceAll('__PLATFORM__', 'windows');
  assert.equal(setupPage(ctx({ platformName: 'windows' })).length - setupPage(ctx({ platformName: 'macos' })).length,
    (template.length - T.setup.replaceAll('__PLATFORM__', 'macos').length));
});

test('every page is rendered, and the init and setup pages know whether local mode is available', () => {
  const on = ctx({ provisionMode: 'dual', activeLocal: true });
  const off = { ...on, localSupported: false };
  const pages = renderShellPages(on);
  assert.deepEqual(pages, { login: loginPage(on), closeConfirm: closeConfirmPage(on), serverConfig: serverConfigPage(on), setup: setupPage(on), init: initPage(on) });
  assert.notEqual(renderShellPages(off).setup, pages.setup);
  assert.notEqual(renderShellPages(off).init, pages.init);
});

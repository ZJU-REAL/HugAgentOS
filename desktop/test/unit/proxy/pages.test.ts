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
  type PageContext,
} from '../../../src/main/proxy/pages.ts';
import { BRAND, SHARED_DIR } from './helpers.ts';

const chrome = loadChromeAssets(SHARED_DIR);

function ctx(patch: Partial<PageContext> = {}, brand: Partial<Brand> = {}): PageContext {
  const fullBrand = { ...BRAND, ...brand };
  return {
    templates: loadPageTemplates(SHARED_DIR),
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

test('custom brand builds keep their own logo', () => {
  assert.equal(brandMark(BRAND), DEFAULT_BRAND_MARK);
  const custom = brandMark({ ...BRAND, name: 'Acme', loginLogoUrl: '/acme".png' });
  assert.equal(custom, '<img class="logo" src="/acme&quot;.png" alt="Acme" onerror="this.style.visibility=\'hidden\'" />');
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
  assert.ok(rendered.server.includes(htmlEscape('https://a.example/?q="x"')));
  // Shell pages in the main window carry the page titlebar; the close-confirm window does not.
  assert.ok(rendered.login.includes('hugagent-mac-titlebar'));
  assert.ok(!rendered.close.includes('hugagent-mac-titlebar'));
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

test('the init and setup pages know whether local mode is available', () => {
  const on = ctx({ provisionMode: 'dual', activeLocal: true });
  const off = { ...on, localSupported: false };
  const pages = renderShellPages(on);
  assert.notEqual(renderShellPages(off).setup, pages.setup);
  assert.notEqual(renderShellPages(off).init, pages.init);
});

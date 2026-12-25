// Title bar chrome and its injection into served pages.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { injectAfterBody, loadChromeAssets, macTitlebarBlock, platformTitlebarBlock, titlebarBlock } from '../../../src/main/proxy/chrome.ts';
import { SHARED_DIR } from './helpers.ts';

const assets = loadChromeAssets(SHARED_DIR);
const FLAGS = { hybrid: false, localCapable: true, website: true };

test('the shell title bars carry their own drag regions; their controls and open menus stay clickable', () => {
  // Parse "selector{declarations}" pairs (comments removed) and find the app-region each selector gets.
  const rules = (css: string): [string, string][] => [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map((m) => [m[1]!.trim(), m[2]!]);
  const region = (css: string, selector: string): string | undefined =>
    rules(css).find(([sel, body]) => sel === selector && body.includes('-webkit-app-region'))?.[1].match(/-webkit-app-region:([\w-]+)/)?.[1];
  assert.equal(region(assets.menuCss, '#hugagent-titlebar'), 'drag');
  assert.equal(region(assets.macCss, '#hugagent-mac-titlebar'), 'drag');
  const noDrag = rules(assets.menuCss).find(([, body]) => body.includes('-webkit-app-region:no-drag'))?.[0] ?? '';
  for (const control of ['button', '[role=menuitem]', '#hugagent-titlebar .tb-drop *']) assert.ok(noDrag.includes(control), control);
});

test('the titlebar lists the entries the menu flags hide', () => {
  const hidden = (flags: typeof FLAGS) => /<header id="hugagent-titlebar"[^>]*>/.exec(platformTitlebarBlock(assets, 'windows', true, flags))![0].match(/data-hide="([^"]*)"/)?.[1];
  assert.equal(hidden({ hybrid: true, localCapable: true, website: true }), 'run_mode server_config local_server');
  assert.equal(hidden({ hybrid: false, localCapable: false, website: false }), 'open_folder website');
  assert.equal(hidden(FLAGS), undefined);
});

test('platform block picks the variant and the SPA/page offsets', () => {
  for (const spa of [true, false]) {
    const windows = platformTitlebarBlock(assets, 'windows', spa, FLAGS);
    assert.equal(platformTitlebarBlock(assets, 'mac', spa, FLAGS), macTitlebarBlock(assets, spa));
    assert.equal(windows, titlebarBlock(assets, spa, FLAGS));
    assert.equal(windows.includes(assets.workspaceCss), spa, 'workspace CSS only goes into the SPA');
  }
});

test('the title bar is injected right after <body>, or in front of a document without one', () => {
  for (const [before, after] of [['<!doctype html><html><body class="platform-macos">', '<main>content</main></body></html>'], ['', '<p>x</p>']] as const) {
    assert.equal(injectAfterBody(before + after, '<header>titlebar</header>'), `${before}<header>titlebar</header>${after}`);
  }
});

// Long user messages start folded with "查看更多"; short ones are left alone.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const output = resolve('node_modules/.tmp/user-message-collapse-browser');
await mkdir(output, { recursive: true });
await build({
  stdin: {
    contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { CollapsibleUserText } from './src/components/chat/CollapsibleUserText';
import { PersonalMessageRow } from './src/components/personal-agent/conversation/PersonalMessageRow';
import './src/styles/index';
import './src/components/personal-agent/personal-agent.css';

const lines = (n) => Array.from({ length: n }, (_, i) => '第 ' + (i + 1) + ' 行').join('\\n');
const messages = {
  short: '一句简短的问题',
  medium: lines(11),
  long: '我现在要迭代当前的问题处置模块，希望把它改成叫“纠错闭环”。\\n\\n' + lines(40),
  wrapping: '长段落'.repeat(160),
};
function Bubble({ id, text }) {
  return (
    <div className="jx-msg user" data-case={id}>
      <div className="jx-msgInner user">
        <div className="jx-msgContent">
          <div className="jx-bubble user jx-md"><CollapsibleUserText className="jx-msgText" text={text} /></div>
        </div>
      </div>
    </div>
  );
}
createRoot(document.getElementById('root')).render(
  <div className="jx-chatList" style={{ padding: 24 }}>
    {Object.entries(messages).map(([id, text]) => <Bubble key={id} id={id} text={text} />)}
    <div data-case="personal">
      <PersonalMessageRow row={{ id: 'pa-1', seq: 1, role: 'user', content: messages.long, work_item_ids: [], task_links: [] }} />
    </div>
  </div>,
);
`,
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  outfile: resolve(output, 'fixture.js'),
  bundle: true,
  format: 'esm',
  jsx: 'automatic',
  define: { 'import.meta.env': '{}' },
  loader: { '.svg': 'dataurl', '.png': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl' },
});

const browser = await chromium.launch({
  headless: true,
  ...(process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}),
});
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('http://collapse.test/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/fixture.js' || path === '/fixture.css') {
      return route.fulfill({
        body: await readFile(resolve(output, path.slice(1))),
        contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css',
      });
    }
    return route.fulfill({
      contentType: 'text/html',
      body: '<html><head><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>',
    });
  });
  await page.goto('http://collapse.test');
  const bubble = id => page.locator(`[data-case="${id}"]`);
  const toggle = id => bubble(id).locator('.jx-userCollapse-toggle');
  const clipHeight = id => bubble(id).locator('.jx-userCollapse').evaluate(el => el.getBoundingClientRect().height);
  // 8 paragraph lines of 1.76em at the bubble's text size (platform typography sets it).
  const fontPx = await bubble('long').locator('.jx-userCollapse').evaluate(el => parseFloat(getComputedStyle(el).fontSize));
  const FOLDED = fontPx * 1.76 * 8;
  const isFolded = async id => Math.abs(await clipHeight(id) - FOLDED) < 1;
  await bubble('long').locator('.jx-userCollapse-toggle').waitFor();

  assert.equal(await toggle('short').count(), 0, 'a short message is not folded');
  assert.equal(await toggle('medium').count(), 0, 'a message just past the folded height is not folded');
  assert.equal(await toggle('wrapping').count(), 0, 'a paragraph that fits in a wide bubble is not folded');

  assert.equal(await toggle('long').textContent(), '查看更多');
  assert.equal(await toggle('long').getAttribute('aria-expanded'), 'false');
  assert.ok(await isFolded('long'), 'a long message is folded to 8 lines');
  if (process.env.SHOT_DIR) await page.screenshot({ path: resolve(process.env.SHOT_DIR, 'collapse-light.png'), fullPage: true });

  await toggle('long').click();
  assert.equal(await toggle('long').textContent(), '收起');
  assert.equal(await toggle('long').getAttribute('aria-expanded'), 'true');
  assert.ok(await clipHeight('long') > FOLDED * 4, 'expanding shows the whole message');

  await toggle('long').click();
  assert.ok(await isFolded('long'), 'collapsing folds it again');

  // Personal Agent: the same fold, and the toggle is not part of the text its copy button copies.
  assert.ok(await isFolded('personal'), 'a long Personal Agent message is folded');
  assert.equal(await bubble('personal').locator('.pa-message-text .jx-userCollapse-toggle').count(), 0);
  assert.equal(await toggle('personal').textContent(), '查看更多');
  await toggle('personal').click();
  assert.ok(await clipHeight('personal') > FOLDED * 4, 'expanding a Personal Agent message shows all of it');
  await toggle('personal').click();
  if (process.env.SHOT_DIR) {
    await bubble('personal').scrollIntoViewIfNeeded();
    await bubble('personal').screenshot({ path: resolve(process.env.SHOT_DIR, 'collapse-personal.png') });
  }

  // Narrow window: the same paragraph now wraps past the threshold and is folded.
  await page.setViewportSize({ width: 420, height: 900 });
  await toggle('wrapping').waitFor();
  assert.ok(await isFolded('wrapping'), 'a paragraph that wraps past 12 lines in a narrow bubble is folded');

  await page.setViewportSize({ width: 1200, height: 900 });
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  if (process.env.SHOT_DIR) {
    await bubble('long').scrollIntoViewIfNeeded();
    await bubble('long').screenshot({ path: resolve(process.env.SHOT_DIR, 'collapse-dark.png') });
  }

  assert.deepEqual(errors, []);
  console.log('user message collapse browser test passed');
} finally {
  await browser.close();
}

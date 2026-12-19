import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { withFixturePage } from './lib/browser-harness.mjs';

const chrome = '../../desktop/shared/chrome/';
const [menu, js, css, progress] = await Promise.all([
  readFile(chrome + 'menu.html', 'utf8'), readFile(chrome + 'menu.js', 'utf8'),
  readFile(chrome + 'menu.css', 'utf8'), readFile('../../desktop/shared/update-progress.html', 'utf8'),
]);
const actions = [], requests = [];
await withFixturePage({
  name: 'desktop-menu-browser', origin: 'http://desktop.test',
  initScript: () => {
    window.eventSockets = [];
    window.WebSocket = class {
      constructor(url) { if (new URL(url).pathname === '/__desktop/events/socket') window.eventSockets.push(this); }
      close() { this.closed = true; }
    };
  },
  html: '<html lang="zh-CN"><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body>'
    + '<script>window.__HG_DESKTOP__={provision_mode:"dual"};localStorage.setItem("jx_lang","zh-CN");</script>'
    + `<style>${css}</style><header id="hugagent-titlebar">${menu}</header><script>${js}</script>`
    + '<div id="root" style="margin:100px"></div><script type="module" src="/fixture.js"></script></body></html>',
  contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { HelpMenu } from './src/components/sidebar/SidebarUtilities';
import { useDesktopUpdateStatus } from './src/desktop/useDesktopUpdateStatus';
import './src/styles/variables.css';
import './src/styles/sidebar.css';
function Fixture() { useDesktopUpdateStatus(); window.fixtureRenders = (window.fixtureRenders || 0) + 1; return <HelpMenu onSetPanel={() => {}} />; }
createRoot(document.getElementById('root')).render(<Fixture />);`,
  onRoute: (url, route) => {
    requests.push(url.pathname);
    if (url.pathname === '/__desktop/update/status') return route.fulfill({ json: { available_version: null, busy: false } });
    if (url.pathname === '/__desktop/menu') { actions.push(url.searchParams.get('action')); return route.abort(); }
    return false;
  },
}, async ({ page, errors, origin }) => {
  const pushStatus = status => page.evaluate(update => window.eventSockets.forEach(s => s.onmessage?.({ data: JSON.stringify({ update }) })), status);
  await page.locator('#root').getByRole('button', { name: '帮助', exact: true }).waitFor();
  await page.locator('[data-menu="file"] > button').click();
  const file = page.locator('#hugagent-file-menu');
  assert.deepEqual(await file.getByRole('menuitem').allTextContents(), ['新建窗口Ctrl+Shift+N', '新建对话Ctrl+N', '打开文件夹…', '退出']);
  await file.getByRole('menuitem', { name: '打开文件夹…' }).click();
  await page.waitForTimeout(100);
  assert.deepEqual(actions, ['open_folder']);
  await page.goto(origin + '/');
  await page.locator('#root').getByRole('button', { name: '帮助', exact: true }).waitFor();
  await pushStatus({ available_version: '2.0.0', busy: false });
  await page.locator('#root').getByRole('button', { name: '帮助', exact: true }).click();
  await page.getByRole('menuitem', { name: '更新到 2.0.0' }).click();
  await page.waitForTimeout(100);
  assert.deepEqual(actions, ['open_folder', 'check_update']);
  await page.goto(origin + '/');
  await page.locator('#root').getByRole('button', { name: '帮助', exact: true }).waitFor();
  await pushStatus({ available_version: '2.0.0', busy: true });
  await page.locator('#root').getByRole('button', { name: '帮助', exact: true }).click();
  await page.getByRole('menuitem', { name: '更新到 2.0.0', disabled: true }).waitFor();
  await pushStatus({ available_version: null, busy: false });
  await page.getByRole('menuitem', { name: '更新到 2.0.0' }).waitFor({ state: 'detached' });
  await page.locator('#root').getByRole('button', { name: '帮助', exact: true }).waitFor();
  const renders = await page.evaluate(() => window.fixtureRenders);
  await pushStatus({ available_version: null, busy: false });
  await page.waitForTimeout(50);
  assert.equal(await page.evaluate(() => window.fixtureRenders), renders, 'unchanged status must not render');
  assert.equal(await page.evaluate(() => window.eventSockets.length), 1, 'reuse one desktop event socket');
  assert.ok(!requests.includes('/__desktop/update/status'), 'no local polling');
  await page.setContent(progress);
  await page.evaluate(() => window.__set(25, 10, 40));
  assert.equal(await page.locator('#p').textContent(), '25%');
  assert.equal(await page.locator('#s').textContent(), '10.0 / 40.0 MB');
  await page.evaluate(() => window.__set(-1, 10, 0));
  assert.match(await page.locator('#f').getAttribute('class'), /indet/);
  await page.evaluate(() => window.__done());
  assert.equal(await page.locator('#t').textContent(), '下载完成，正在安装…');
  assert.deepEqual(errors, []);
  console.log('desktop menu/update browser checks passed');
});

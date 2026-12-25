import assert from 'node:assert/strict';
import { buildFixture, openFixturePage, withBrowser } from './lib/browser-harness.mjs';

const scenarios = ['slow', 'long', 'failure', 'switch', 'stale-action'];
if (process.argv[2] && ![...scenarios, 'http'].includes(process.argv[2])) {
  throw new Error('Unknown file-open test scenario: ' + process.argv[2]);
}
const { output } = await buildFixture({
  name: 'file-open-browser',
  contents: `
import { createRoot } from 'react-dom/client';
import { useState } from 'react';
import { ConfigProvider } from 'antd';
import { FileOpenControl } from './src/components/file/FileOpenControl';
import { DeliveredFiles } from './src/components/chat/DeliveredFiles';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
import './src/styles/variables.css';
import './src/styles/common.css';
useDeploymentModeStore.setState({ isDesktop: true, provisionMode: 'dual' });
function Fixture() {
  const [id, setId] = useState('report');
  const [phase, setPhase] = useState();
  const standalone = new URLSearchParams(location.search).has('control');
  return <ConfigProvider theme={{token: {motion: false}}}>
    <button onClick={() => setId('second')}>Switch file</button>
    <main style={{margin: '24px 16px'}}>
      {standalone ? <section data-native-control>
        <FileOpenControl file={{file_id: id, name: '测试文档.md', origin: 'local'}} onPhase={setPhase} />
        <span role="status">{phase?.message}</span>
      </section> : <DeliveredFiles artifacts={[{file_id: id, name: '测试文档.md', origin: 'local'}]} />}
    </main>
  </ConfigProvider>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
`,
});
const apps = Array.from({length: 60}, (_, i) => ({id: 'app-' + i, name: 'Editor ' + i, icon: null}));
await withBrowser(async (browser) => {

  for (const scenario of (process.argv[2] ? [process.argv[2]] : scenarios)) {
    const opened = [], queries = [];
    let releaseApps;
    const gate = new Promise(resolve => {releaseApps = resolve;});
    const {page, errors} = await openFixturePage(browser, {
      origin: 'http://file-open.test', output, viewport: {width: 654, height: 540}, goto: false,
      style: 'body{margin:0;font:14px Arial}', initScript: () => localStorage.setItem('jx_lang', 'zh-CN'),
      onRoute: async (url, route) => {
      const request = route.request();
      if (scenario === 'http' && url.pathname.startsWith('/api/')) {
        const response = await route.fetch({url: process.env.FILE_OPEN_E2E_BASE + url.pathname + url.search});
        if (request.method() === 'POST' && response.ok()) opened.push(request.postDataJSON());
        return route.fulfill({response});
      }
      if (url.pathname.endsWith('/applications')) {
        if (url.searchParams.get('include_icons') !== 'true') queries.push(url.pathname);
        if (scenario === 'slow' || (scenario === 'switch' && url.pathname.includes('/report/'))) await gate;
        if (scenario === 'failure' && queries.length === 1) return route.fulfill({status: 503, json: {detail: 'Unavailable'}});
        return route.fulfill({json: {applications: apps, default_id: 'app-0'}});
      }
      if (url.pathname.endsWith('/open')) {
        if (scenario === 'stale-action' && url.pathname.includes('/report/')) await gate;
        assert.equal(url.searchParams.get('hg_target'), 'local', 'native actions retain local routing');
        opened.push({path: url.pathname, ...request.postDataJSON()});
        return route.fulfill({json: {ok: true}});
      }
      return false;
      },
    });
    await page.goto('http://file-open.test/' + (scenario === 'stale-action' ? '?control=1' : ''));
    const card = page.locator(scenario === 'stale-action' ? '[data-native-control]' : '[data-presented-file]');
    const main = card.locator('.hg-delivery-open');
    await main.waitFor();
    if (scenario === 'stale-action') {
      await main.click();
      await card.getByRole('status').filter({hasText:'正在打开文件…'}).waitFor();
      await page.getByRole('button', {name:'Switch file'}).click();
      await page.waitForFunction(() => document.querySelector('[data-native-control] [role="status"]').textContent === '', undefined, {timeout:2000});
      assert.equal(await card.getByRole('status').textContent(), '',
        'Changing the target clears the previous action status in the same component instance');
      const oldResponse = page.waitForResponse(r => r.url().includes('/report/open'));
      releaseApps();
      await oldResponse;
      await main.click();
      await card.getByRole('status').filter({hasText:'已打开文件'}).waitFor();
      assert.equal(opened.at(-1).path, '/api/files/second/open');
    } else if (scenario === 'http') {
      await main.click();
      await card.getByRole('status').filter({hasText: '已打开文件'}).waitFor();
      await card.getByRole('button', {name: '打开所在文件夹', exact: true}).click();
      await card.getByRole('status').filter({hasText: '已显示文件'}).waitFor();
      await card.getByRole('button', {name: '打开选项', exact: true}).click();
      const menu = page.getByRole('menu');
      await page.getByRole('menuitem', {name: 'Editor 59', exact: true}).waitFor({state:'attached'});
      await menu.hover();
      await page.mouse.wheel(0, 10000);
      await page.getByRole('menuitem', {name: 'Editor 59', exact: true}).click();
      await card.getByRole('status').filter({hasText: '已打开文件'}).waitFor();
      assert.deepEqual(opened, [{action:'open'}, {action:'reveal'}, {action:'open',application:'viewer-59.desktop'}]);
      for (const [id, body, status, user] of [
        ['private', {action:'open'}, 403, 'owner'],
        ['report', {action:'open'}, 401, 'anonymous'],
        ['missing', {action:'open'}, 404, 'owner'],
        ['escape', {action:'open'}, 404, 'owner'],
        ['report', {action:'open',application:'/untrusted/program'}, 400, 'owner'],
      ]) {
        const result = await fetch(process.env.FILE_OPEN_E2E_BASE + '/api/files/' + id + '/open', {
          method:'POST', headers:{'Content-Type':'application/json','x-fixture-user':user}, body:JSON.stringify(body),
        });
        assert.equal(result.status, status, id + ' must be rejected before any OS action');
      }
      const denied = await fetch(process.env.FILE_OPEN_E2E_BASE + '/api/files/private/applications?include_icons=false');
      assert.equal(denied.status, 403);
    } else if (scenario === 'slow') {
      assert.equal(queries.length, 0, 'rendering does not enumerate applications');
      await card.getByRole('button', {name: '打开选项', exact: true}).click();
      await page.getByRole('menuitem', {name: '正在获取应用列表'}).waitFor();
      assert.equal(queries.length, 1, 'discovery is now pending');
      assert.equal(await main.isEnabled(), true, 'default open must not wait for application discovery');
      await main.click();
      await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent.includes('已打开文件'));
      assert.deepEqual(opened[0], {path: '/api/files/report/open', action: 'open'});
      const folder = card.getByRole('button', {name: '打开所在文件夹', exact: true});
      assert.equal(await folder.isEnabled(), true);
      await folder.click();
      assert.equal(opened.at(-1).action, 'reveal');
      assert.equal(queries.length, 1, 'default actions neither wait for nor restart discovery');
    } else if (scenario === 'long') {
      await card.getByRole('button', {name: '打开选项', exact: true}).click();
      await page.getByRole('menuitem', {name: 'Editor 59', exact: true}).waitFor({state: 'attached'});
      await page.setViewportSize({width:320,height:420});
      const box = await page.getByRole('menu').boundingBox();
      assert.ok(box.y >= 0 && box.y + box.height <= 420 && box.x >= 0 && box.x + box.width <= 321,
        'application menu stays in the viewport: ' + JSON.stringify(box));
      const menu = page.getByRole('menu');
      await menu.focus();
      await page.keyboard.press('End');
      await page.waitForFunction(() => document.activeElement?.getAttribute('role') === 'menuitem' && document.activeElement.textContent.includes('Editor 59'));
      await page.keyboard.press('Enter');
      await card.getByRole('status').filter({hasText:'已打开文件'}).waitFor();
      assert.equal(opened.at(-1).application, 'app-59');
    } else if (scenario === 'failure') {
      await card.getByRole('button', {name: '打开选项', exact: true}).click();
      await page.getByRole('menuitem', {name: '刷新应用列表'}).click();
      await page.getByRole('menuitem', {name: 'Editor 1', exact: true}).waitFor();
      assert.equal(queries.length, 2);
    } else if (scenario === 'switch') {
      await card.getByRole('button', {name: '打开选项', exact: true}).click();
      await page.getByRole('button', {name: 'Switch file'}).click();
      releaseApps();
      await main.click();
      assert.equal(opened.at(-1).path, '/api/files/second/open', 'stale discovery cannot change the target');
    }
    releaseApps();
    assert.deepEqual(errors, []);
    await page.close();
    console.log('PASS', scenario);
  }
});

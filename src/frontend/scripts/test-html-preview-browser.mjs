import assert from 'node:assert/strict';
import { withFixturePage } from './lib/browser-harness.mjs';

let status = 401, body = JSON.stringify({ detail: '请先登录' }), contentType = 'application/json', version = 0;
const requests = [];

await withFixturePage({
  name: 'html-preview-browser',
  origin: 'https://preview.test',
  useFixturePlugin: true,
  css: false,
  svgBody: null,
  contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { CanvasPanel } from './src/components/canvas/CanvasPanel';
import { useCanvasStore } from './src/stores/canvasStore';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
useDeploymentModeStore.setState({isDesktop:true,provisionMode:'dual',activeLocal:false});
const file={file_id:'page',name:'预览.html',url:'/files/page',origin:'local',mime_type:'text/html'};
useCanvasStore.getState().openCanvas(file);
function Fixture(){return <><button onClick={()=>useCanvasStore.getState().openCanvas(file)}>Reopen</button><button onClick={()=>useCanvasStore.getState().openCanvas({...file,file_id:"external",url:"https://external.test/page.html",origin:"cloud"})}>External</button><CanvasPanel/></>}
createRoot(document.getElementById('root')).render(<Fixture/>);
`,
  beforeGoto: async ({ page }) => {
    await page.route('https://external.test/**', (route) => route.fulfill({ contentType: 'text/html', body: '<!doctype html><h1>External HTML</h1>' }));
  },
  onRoute: (url, route) => {
    if (url.pathname === '/api/files/page') {
      requests.push(url);
      return route.fulfill({ status, contentType, body });
    }
    return false;
  },
}, async ({ page }) => {
 await page.locator('.jx-viewerState').waitFor({timeout:5000});
 assert.match(await page.locator('.jx-viewerState').innerText(),/登录|身份/);
 assert.equal(await page.locator('iframe').count(),0,'API errors must not be embedded as HTML');
 for(status of [403,404]){
  await page.getByRole('button',{name:'Reopen'}).click();
  await page.waitForFunction(expected=>document.querySelector('.jx-viewerState')?.textContent?.includes(expected),status===403?'无权':'删除');
 }
 status=200;contentType='text/html';
 for(version of [1,2]){
  body='<!doctype html><html><head><meta charset="utf-8"><base href="https://assets.test/"></head><body><h1>内容 '+version+'</h1><script>try{parent.localStorage.getItem("secret");document.body.dataset.isolated="no"}catch{document.body.dataset.isolated="yes"}</script></body></html>';
  await page.getByRole('button',{name:'Reopen'}).click();
  await page.frameLocator('iframe').getByRole('heading',{name:'内容 '+version}).waitFor();
  assert.equal(await page.locator('iframe').getAttribute('sandbox'),'allow-scripts');
  assert.equal(await page.frameLocator('iframe').locator('html').evaluate(el=>el.ownerDocument.compatMode),'CSS1Compat');
  assert.equal(await page.frameLocator('iframe').locator('body').getAttribute('data-isolated'),'yes');
  assert.equal(await page.frameLocator('iframe').locator('html').evaluate(el=>el.ownerDocument.baseURI),'https://assets.test/');
 }
 assert.ok(requests.every(url=>url.searchParams.get('hg_target')==='local'));
 assert.notEqual(requests.at(-1).searchParams.get('v'),requests.at(-2).searchParams.get('v'));
 await page.getByRole('button',{name:'External',exact:true}).click();
 await page.frameLocator('iframe').getByRole('heading',{name:'External HTML'}).waitFor({timeout:5000});
 assert.equal(await page.locator('iframe').getAttribute('sandbox'),'allow-scripts');
 console.log('HTML preview: readable 401/403/404, local routing, sandbox isolation and fresh reopen passed');
});

import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { withCanvasLayoutFixture } from './lib/canvas-fixture.mjs';

const saves = [];
await withCanvasLayoutFixture({
  name: 'canvas-split-browser',
  exposeStore: true,
  viewport: { width: 1660, height: 950 },
  timeout: 10000,
  style: '*{box-sizing:border-box}body{margin:0;font:15px Arial;color:var(--color-text);background:var(--color-bg-container)}nav{height:40px}.shell{display:flex;height:calc(100vh - 40px)}.navigation{width:220px;flex:none}.jx-appMainLayout{flex:1}',
  onRoute: (url, route) => {
    const text = url.pathname.match(new RegExp('/v1/file/([^/]+)/text$'));
    if (text) {
      let content = 'Content ' + text[1];
      if (route.request().method() === 'PUT') {
        const payload = route.request().postDataJSON();
        content = payload.content;
        saves.push(text[1]);
      }
      return route.fulfill({ json: { code: 0, data: { file_id: text[1], name: text[1] + '.txt', content, revision: 'r1', size: content.length, can_edit: true } } });
    }
    return false;
  },
}, async ({ page, output, errors }) => {
 await page.evaluate(()=>window.canvasStore.getState().openSidebar());
 await page.getByRole('button',{name:'上传文件',exact:true}).waitFor();
 await page.getByRole('tab',{name:/新标签页/}).waitFor();
 await page.getByRole('button',{name:'全屏',exact:true}).click();
 await page.waitForFunction(()=>{
  const root=document.querySelector('.jx-canvasSplit').getBoundingClientRect();
  const launcher=document.querySelector('.jx-canvasLauncher').getBoundingClientRect();
  return root.width>1000 && Math.abs(root.right-launcher.right)<2 && Math.abs(root.left-launcher.left)<2;
 });
 await page.screenshot({path:resolve(output,'empty-fullscreen.png'),animations:'disabled'});
 await page.getByRole('button',{name:'关闭「新标签页」',exact:true}).click();
 await page.waitForFunction(()=>!window.canvasStore.getState().isOpen);
 const open=async id=>page.evaluate(id=>window.canvasStore.getState().openCanvas({file_id:id,name:id+'.txt',url:'/files/'+id,mime_type:'text/plain'}),id);
 await open('a'); await open('b'); await open('c');
 await page.getByRole('button',{name:'分屏',exact:true}).click();
 const left=page.getByRole('region',{name:'左侧分屏',exact:true});
 const right=page.getByRole('region',{name:'右侧分屏',exact:true});
 const editor=pane=>pane.getByRole('textbox',{name:'文件内容',exact:true});
 await editor(left).waitFor(); await editor(right).waitFor();
 assert.equal(await editor(left).inputValue(),'Content c');
 assert.equal(await editor(right).inputValue(),'Content a');
 await editor(right).fill('right unsaved');
 await editor(left).fill('left saved');
 await page.keyboard.press('Control+s');
 await page.waitForFunction(()=>!window.canvasStore.getState().tabs.find(t=>t.artifact?.file_id==='c').dirty);
 assert.deepEqual(saves,['c']);
 assert.equal(await editor(right).inputValue(),'right unsaved','saving the left pane must preserve right draft');
 await left.getByRole('tab',{name:/^b/}).click();
 await editor(left).waitFor();
 assert.equal(await editor(left).inputValue(),'Content b');
 assert.equal(await editor(right).inputValue(),'right unsaved','switching left must not remount right');
 await right.getByRole('button',{name:'合并分屏',exact:true}).click();
 await page.getByRole('dialog').waitFor();
 await page.getByRole('button',{name:'取消',exact:true}).click();
 await page.getByRole('dialog').waitFor({state:'hidden'});
 assert.equal(await editor(right).inputValue(),'right unsaved');
 // The keyboard separator changes actual geometry, not just a CSS marker.
 const divider=page.getByRole('separator',{name:'调整分屏大小',exact:true});
 const before=(await left.boundingBox()).width;
 await divider.focus(); await page.keyboard.press('ArrowLeft');
 await page.waitForFunction(before=>document.querySelector('.jx-canvasSplit-pane').getBoundingClientRect().width<before-10,before);
 assert.ok((await left.boundingBox()).width<before-10);
 const rect=await divider.boundingBox();
 await page.mouse.move(rect.x+2,rect.y+200); await page.mouse.down();
 await page.mouse.move(rect.x+80,rect.y+200,{steps:5}); await page.mouse.up();
 await page.waitForFunction(before=>document.querySelector('.jx-canvasSplit-pane').getBoundingClientRect().width>before,before);
 await divider.dblclick();
 await right.getByRole('button',{name:'全屏',exact:true}).click();
 await page.getByRole('button',{name:'退出全屏',exact:true}).waitFor();
 await page.keyboard.press('Escape');
 await page.getByRole('button',{name:'全屏',exact:true}).waitFor();
 await right.getByRole('button',{name:'新建标签页',exact:true}).click();
 await right.getByRole('button',{name:'上传文件',exact:true}).waitFor();
 assert.equal(await editor(left).inputValue(),'Content b');
 await page.keyboard.press('Escape');
 assert.equal(await editor(right).inputValue(),'right unsaved');
 await page.screenshot({path:resolve(output,'split.png'),animations:'disabled'});
 await page.evaluate(()=>document.documentElement.dataset.theme='dark');
 await page.screenshot({path:resolve(output,'split-dark.png'),animations:'disabled'});
 // Narrow screens retain reachable controls without page overflow.
 await page.setViewportSize({width:760,height:820});
 const controls=right.getByRole('button',{name:'返回对话',exact:true}).last();
 await controls.click();
 await page.getByRole('dialog').waitFor();
 await page.getByRole('button',{name:'取消',exact:true}).click();
 await page.getByRole('dialog').waitFor({state:'hidden'});
 assert.equal(await editor(right).inputValue(),'right unsaved');
 await page.setViewportSize({width:1660,height:950});
 await right.getByRole('button',{name:'合并分屏',exact:true}).click();
 await page.getByRole('button',{name:'不保存',exact:true}).click();
 await page.waitForFunction(()=>!window.canvasStore.getState().isSplit);
 assert.equal(await page.locator('.jx-canvasSplit-pane').count(),1);
 assert.ok((await page.locator('.jx-canvasSplit-pane').boundingBox()).width>600);
 await page.getByRole('button',{name:'收起右侧面板',exact:true}).click();
 await page.waitForFunction(()=>!window.canvasStore.getState().isOpen);
 await page.evaluate(()=>window.canvasStore.getState().openSidebar());
 await page.locator('.jx-canvasSplit-pane').waitFor();
 // Store transitions also cover an empty second pane and a plugin callback in the unfocused pane.
 const invariants=await page.evaluate(()=>{
  const store=window.canvasStore;
  store.getState().resetSidebar();
  store.getState().openPluginView({slug:'fixture',canvasId:'left',status:'success'});
  const first=store.getState().activeTabId;
  store.getState().toggleSplit();
  const empty=store.getState().paneTabs.secondary===null;
  store.getState().focusPane('secondary');
  store.getState().toggleSplit();
  const mergedEmpty=store.getState().activeTabId===first && store.getState().pluginTarget.canvasId==='left';
  store.getState().toggleSplit();
  store.getState().focusPane('secondary');
  store.getState().openPluginView({slug:'fixture',canvasId:'right',status:'success'});
  const second=store.getState().activeTabId;
  store.getState().updatePluginView({title:'Left updated'},first);
  const isolated=store.getState().activeTabId===second
    && store.getState().tabs.find(tab=>tab.id===first).target.title==='Left updated'
    && store.getState().pluginTarget.title===undefined;
  store.getState().activateTab(first);
  const owner=store.getState().activePane==='primary' && store.getState().paneTabs.secondary===second;
  store.getState().closeTab(first);
  const kept=store.getState().tabs.length===1 && store.getState().paneTabs.secondary===second;
  store.getState().resetSidebar();
  return {empty,mergedEmpty,isolated,owner,kept,reset:!store.getState().isSplit && store.getState().activePane==='primary'};
 });
 assert.deepEqual(invariants,{empty:true,mergedEmpty:true,isolated:true,owner:true,kept:true,reset:true});
 assert.deepEqual(errors,[]);
 console.log('Split panes: independent edits/tabs/save, dirty confirmations, resize, fullscreen/Escape, scoped launcher, dark/mobile, merge and reopen passed');
});

import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { withCanvasLayoutFixture } from './lib/canvas-fixture.mjs';

await withCanvasLayoutFixture({
  name: 'canvas-layout-browser',
  viewport: { width: 1340, height: 900 },
  style: '*{box-sizing:border-box}body{margin:0;font:15px Arial;color:var(--color-text);background:var(--color-bg-container)}nav{height:40px}.shell{display:flex;height:calc(100vh - 40px)}.navigation{width:280px;flex:none;background:var(--color-bg-layout);padding:24px}.jx-appMainLayout{flex:1}.jx-chatWrap{justify-content:space-between}',
  svgBody: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"><rect width="24" height="24" fill="#467ff7"/></svg>',
  onRoute: (url, route) => {
    if (url.pathname === '/api/files/report') return route.fulfill({ contentType: 'text/plain', body: '项目原文件预览。正文与对话各自排版。' });
    return false;
  },
}, async ({ page, output, errors }) => {
 await page.getByRole('button',{name:'Preview',exact:true}).click();
 await page.locator('.jx-canvas').waitFor();
 const check=async(label,split)=>{
  await page.waitForTimeout(350);
  const dimensions=await page.evaluate(()=>{
   const pane=document.querySelector('.jx-primaryPane'), bar=document.querySelector('.jx-composerBar');
   const bounds=bar.getBoundingClientRect();
   const escaped=[...bar.querySelectorAll('button, [role=button], .jx-modelEffortStatic')].filter(el=>{const r=el.getBoundingClientRect();return r.width>0&&(r.left<bounds.left-1||r.right>bounds.right+1);}).map(el=>el.className);
   const text=document.querySelector('.jx-bubble');
   return {width:pane.getBoundingClientRect().width,escaped,textWidth:text.clientWidth,textScroll:text.scrollWidth,screen:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth};
  });
  await page.screenshot({path:resolve(output,label+'.png'),animations:'disabled'});
  if(split)assert.ok(dimensions.width>=420,JSON.stringify(dimensions));
  assert.deepEqual(dimensions.escaped,[],label);
  assert.ok(dimensions.textScroll<=dimensions.textWidth+1,JSON.stringify(dimensions));
  assert.ok(dimensions.scroll<=dimensions.screen,JSON.stringify(dimensions));
 };
 await check('split',true);
 const handle=page.locator('.jx-canvas-dragHandle'); const box=await handle.boundingBox();
 await page.mouse.move(box.x+2,box.y+50);await page.mouse.down();await page.mouse.move(300,box.y+50,{steps:8});await page.mouse.up();
 await check('drag-limit',true);
 await handle.focus();await page.keyboard.press('ArrowLeft');await check('keyboard-limit',true);
 await page.keyboard.press('ArrowRight');await check('keyboard-resize',true);
 await page.setViewportSize({width:1100,height:820});await check('narrow-overlay',false);
 const canvas=await page.locator('.jx-canvasPanelSlot').boundingBox();const main=await page.locator('.jx-appMainLayout').boundingBox();
 assert.ok(Math.abs(canvas.width-main.width)<=9,'narrow preview should cover the main area');
 await page.getByRole('button',{name:'收起右侧面板',exact:true}).click();
 await page.locator('.jx-canvas').waitFor({state:'detached'});
 await page.setViewportSize({width:760,height:820});await check('narrow-chat',false);
 await page.locator('.tiptap').fill('继续优化报告');
 await page.getByRole('button',{name:'发送',exact:true}).click();
 assert.equal(await page.locator('html').getAttribute('data-sent'),'true');
 await page.getByRole('button',{name:'切换模型与思考强度'}).click();
 await page.getByRole('menu').waitFor();
 const menu=await page.getByRole('menu').boundingBox();
 assert.ok(menu.x>=0&&menu.x+menu.width<=760,'model menu should fit the window');
 await page.getByRole('button',{name:'Dark',exact:true}).click();await check('dark-chat',false);
 assert.deepEqual(errors,[]);
 console.log('Canvas layout: split, mouse/keyboard resizing, overlay, long text, composer, menu, collapse and send callback passed');
});

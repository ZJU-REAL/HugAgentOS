import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { DEFAULT_WORKBENCH_PROJECT, DEFAULT_WORKBENCH_TASK, withWorkbenchAppFixture } from './lib/workbench-app-fixture.mjs';

// 个人加三个团队各 9 个：每组都不折叠，整页仍然长到要滚动。
const project = DEFAULT_WORKBENCH_PROJECT;
const task = DEFAULT_WORKBENCH_TASK;
const projects = Array.from({ length: 36 }, (_, n) => ({
  ...project,
  project_id: 'project-' + n,
  name: 'Project ' + n,
  description: 'A page scrolling regression project',
  ...(n % 4 ? { kind: 'team', team_id: 'team-' + (n % 4), team_name: 'Team ' + (n % 4) } : {}),
}));
const files = Array.from({ length: 60 }, (_, n) => ({ name: 'Document ' + n + '.txt', path: 'Document ' + n + '.txt', is_directory: false, size: 100, modified_at: '2026-10-01T10:00:00Z' }));
const space = { space_id: 'personal', name: 'Personal files', kind: 'personal', permission: 'admin', mount_path: '/personal' };
const apps = Array.from({ length: 30 }, (_, n) => ({
  applicationKey: 'external:app_' + n, revision: 1, enabled: true,
  declaration: { schemaVersion: '1.0.0', id: 'app_' + n, title: 'Scenario ' + n, description: 'Scenario application ' + n, target: { kind: 'external', mode: 'browser', url: 'https://example.test/app/' + n } },
  availability: { available: true, reason: null }, navigation: { defaultPinned: false, forced: false },
}));

await withWorkbenchAppFixture({
  name: 'module-pages',
  origin: 'http://127.0.0.1:5307',
  serveIcons: true,
  extraApps: apps,
  extraImports: `import { useCanvasStore } from './src/stores/canvasStore';
import { useAutomationChatStore } from './src/stores/automationChatStore';
import { useChatStore } from './src/stores/chatStore';`,
  extraWorkbenchApi: `preview: () => useCanvasStore.getState().openCanvas({file_id:'report',name:'Report.txt',url:'/files/report',mime_type:'text/plain'}),
  automationSelection: () => {
    const state = useAutomationChatStore.getState();
    return {taskId:state.activeGroup?.taskId,runId:state.selectedRunId,chatId:useChatStore.getState().currentChatId};
  },`,
  onApi: async (path, _url, route) => {
    if (path === '/files/report') { await route.fulfill({ contentType: 'text/plain', body: 'Scheduled report preview' }); return 'HANDLED'; }
    if (path === '/v1/file/report/text') return { content: 'Scheduled report preview', revision: 'fixture-1', can_edit: false };
    if (path === '/v1/catalog') return { skills: Array.from({ length: 36 }, (_, n) => ({ id: 'skill-' + n, name: 'Skill ' + n, desc: 'Useful skill ' + n, enabled: true, owner: 'self' })), agents: [], mcp: [], kb: [] };
    if (path === '/v1/content/docs') return { updates: Array.from({ length: 36 }, (_, n) => ({ date: '10.18', year: '2026', title: 'Update ' + n, category: '体验优化', desc: 'A useful product update with a clear explanation.' })), capabilities: [] };
    if (path === '/v1/projects') return { items: projects, pagination: { has_next: false } };
    if (path === '/v1/automations') return Array.from({ length: 36 }, (_, n) => ({ ...task, task_id: 'task-' + n, name: 'Scheduled report ' + n }));
    if (path === '/v1/myspace/mounts') return { items: [space], revision: '1' };
    if (path === '/v1/myspace/entries') return { space, path: '', entries: files, next_cursor: null };
    if (path === '/v1/sites') return { items: Array.from({ length: 36 }, (_, n) => ({ site_id: 'site-' + n, title: 'Site ' + n, slug: 'site-' + n, status: 'published', url: 'https://example.test/site/' + n, visibility: 'private', created_at: '2026-10-01T10:00:00Z' })), pagination: { total_items: 36 } };
    if (path === '/v1/applications') return { items: [] };
    return undefined;
  },
}, async ({ page, output, origin, errors }) => {
  await page.locator('.jx-composerEditor').waitFor();
  await page.getByText('Ordinary saved chat', {exact:true}).waitFor();
  // The scheduled-task card lives in the run monitor rail, which only shows on a wide column.
  await page.setViewportSize({width:1920, height:900});
  await page.evaluate(() => window.__workbench.open('/automation/task-one/conversations/task-chat'));
  await page.locator('.jx-runMonitor-schedule').waitFor();
  const selection = {taskId:'task-one',runId:'run-one',chatId:'task-chat'};
  assert.deepEqual(await page.evaluate(() => window.__workbench.automationSelection()), selection);
  for (const width of [1920, 1280]) {
    await page.setViewportSize({width, height:900});
    for (const fullscreen of [false, true]) {
      await page.evaluate(() => window.__workbench.preview());
      await page.locator('.jx-canvas').waitFor();
      // The rail updates after the Canvas mounts and the column width is measured.
      await page.locator('.jx-runMonitor-schedule').waitFor({state:'hidden'});
      if (fullscreen) {
        await page.getByRole('button',{name:'全屏',exact:true}).click();
        await page.getByRole('button',{name:'退出全屏',exact:true}).waitFor();
      }
      await page.getByText('Scheduled report preview', {exact:true}).waitFor();
      assert.deepEqual(await page.evaluate(() => window.__workbench.automationSelection()), selection);
      assert.equal(new URL(page.url()).pathname, '/automation/task-one/conversations/task-chat');
      await page.screenshot({path:resolve(output,'automation-canvas-'+width+'-'+fullscreen+'.png'),animations:'disabled'});
      await page.getByRole('button',{name:'收起右侧面板',exact:true}).click();
      await page.locator('.jx-canvas').waitFor({state:'detached'});
      await page.locator('.jx-runMonitor-schedule').waitFor({state:width >= 1920 ? 'visible' : 'attached'});
      assert.deepEqual(await page.evaluate(() => window.__workbench.automationSelection()), selection);
    }
  }
  await page.evaluate(() => window.__workbench.preview());
  await page.locator('.jx-canvas').waitFor();
  await page.evaluate(() => window.__workbench.open('/c/ordinary'));
  await page.locator('.jx-canvas').waitFor({state:'detached'});
  await page.locator('.jx-runMonitor-schedule').waitFor({state:'detached'});
  assert.deepEqual(await page.evaluate(() => window.__workbench.automationSelection()), {taskId:undefined,runId:null,chatId:'ordinary'});
  await page.setViewportSize({width:1920, height:900});
  await page.evaluate(() => window.__workbench.open('/automation/task-one/conversations/task-chat'));
  await page.locator('.jx-runMonitor-schedule').waitFor();
  assert.deepEqual(await page.evaluate(() => window.__workbench.automationSelection()), selection);
  await page.locator('.jx-runMonitor-schedule').screenshot({path:resolve(output,'automation-schedule-card.png'),animations:'disabled'});
  console.log('automation Canvas: scheduled-task card hides during preview and fullscreen, then returns with selection preserved at two desktop widths');
  if (!process.argv.includes('--scroll-only')) {
  await page.evaluate(() => window.__workbench.open('/app-center'));
  const center = page.locator('.jx-page');
  await center.locator('[data-application-open="builtin:plan_mode"]').waitFor();
  const keys = await center.locator('[data-application-open]').evaluateAll(nodes => nodes.map(n => n.dataset.applicationOpen));
  assert.deepEqual(keys, ['builtin:plan_mode', ...apps.map(app => app.applicationKey)], 'App Center contains mode commands and concrete applications, never shell modules');
  assert.equal(await center.locator('.jx-appCenter [data-application-open]').count(), 31, 'every available application has a tile');
  assert.equal(await center.getByRole('searchbox').count(), 0, 'App Center retains the original card-only presentation');
  await page.screenshot({path:resolve(output,'app-center-top.png'),animations:'disabled'});
  await center.locator('[data-application-open="builtin:plan_mode"]').focus();
  await page.keyboard.press('Enter');
  await page.locator('.jx-composerEditor').waitFor();
  await page.getByText('计划模式', {exact:true}).first().waitFor();

  }
  for (const layout of ['modern', 'classic']) {
   await page.evaluate(layout => window.__workbench.layout(layout), layout);
   for (const width of [1920, 1280, 390]) {
    await page.setViewportSize({width, height:720});
    for (const [path, ready] of [['/projects','.jx-projectList .jx-rowTitle'],['/my-space/assets','.jx-row'],['/sites','.jx-sites-list .jx-row'],['/app-center','.jx-appCenter button'],['/ability-center/skills','.jx-libRows .jx-rowTitle'],['/automation','.jx-taskList .jx-rowTitle'],['/help','.jx-updates h2'],['/lab','.jx-lab .jx-tile']]) {
     await page.evaluate(path => window.__workbench.open(path), path);
     const panel = path === '/help' ? 'docs' : path.split('/')[1].replaceAll('-', '_');
     await page.locator('.jx-panel[data-panel="'+panel+'"] '+ready).first().waitFor();
     await page.waitForURL('**'+path);
     await page.locator('.jx-panel').evaluate(async node => {
       await Promise.all(node.getAnimations({subtree:true}).filter(animation=>animation.effect?.getTiming().iterations!==Infinity).map(animation=>animation.finished.catch(()=>{})));
     });
     await page.evaluate(() => new Promise(requestAnimationFrame));
     const metrics = await page.locator('.jx-content').evaluate(content => {
      const visible = node => {const r=node.getBoundingClientRect();return r.width>0&&r.height>0;};
      const owners = [content,...content.querySelectorAll('*')].filter(node => visible(node) && /auto|scroll/.test(getComputedStyle(node).overflowY) && node.scrollHeight>node.clientHeight+2);
      const pane = content.getBoundingClientRect();
      return {right:pane.right, viewport:innerWidth, pageOverflow:document.documentElement.scrollWidth>innerWidth+1,
       owners:owners.map(node=>({className:node.className,right:node.getBoundingClientRect().right,height:node.clientHeight,scroll:node.scrollHeight}))};
     });
     assert.equal(metrics.pageOverflow,false,path+' has no horizontal page overflow');
     // A list and its detail scroll separately inside the card.
     if (path.startsWith('/ability-center') || path === '/sites') continue;
     if (path === '/lab' && !metrics.owners.length) continue;
     assert.equal(metrics.owners.length,1,path+' has one page scroll owner: '+JSON.stringify(metrics));
     assert.ok(Math.abs(metrics.owners[0].right-metrics.right)<2,path+' scrollbar belongs at page edge: '+JSON.stringify(metrics));
     const reading = ['/projects','/automation'].includes(path) ? ['.jx-page',880] : path.startsWith('/my-space') ? ['.jx-spacePage',880] : path === '/app-center' ? ['.jx-page',880] : null;
     if (reading) {
       const column = await page.locator(String(reading[0])).boundingBox();
       const pane = await page.locator('.jx-content').boundingBox();
       assert.ok(column.width <= Number(reading[1])+1,path+' keeps its reading width');
       assert.ok(Math.abs(column.x+column.width/2-(pane.x+pane.width/2))<2,path+' keeps content centered');
     }
     const scroller = page.locator('.jx-content');
     const before = await scroller.evaluate(node=>node.scrollTop);
     assert.ok(before < 1,path+' begins at top after module navigation');
     const box = await scroller.boundingBox();
     await page.mouse.move(box.x+box.width-30,box.y+box.height/2);
     await page.mouse.wheel(0,500);
     await page.waitForFunction(before=>document.querySelector('.jx-content').scrollTop>before,before);
     if (width===1920 && layout==='modern') await page.screenshot({path:resolve(output,path.split('/')[1]+'.png'),animations:'disabled'});
    }
    // Settings is a card over the current page: the address and the page behind it stay put.
    const behind = page.url();
    await page.evaluate(() => window.__workbench.open('/settings/profile'));
    await page.locator('.jx-settingsDialog .jx-choiceThumb').first().waitFor();
    await page.waitForFunction(() => getComputedStyle(document.querySelector('.jx-settingsDialog')).opacity === '1');
    assert.equal(page.url(), behind, 'opening settings keeps the current address');
    const body = await page.locator('.jx-settingsBody').evaluate(node => ({overflowY:getComputedStyle(node).overflowY, pageOverflow:document.documentElement.scrollWidth>innerWidth+1}));
    assert.equal(body.overflowY, 'auto', 'settings content scrolls inside the card');
    assert.equal(body.pageOverflow, false, 'settings card has no horizontal page overflow at '+width);
    if (width===1920 && layout==='modern') await page.screenshot({path:resolve(output,'settings.png'),animations:'disabled'});
    if (width===390 && layout==='modern') await page.screenshot({path:resolve(output,'settings-phone.png'),animations:'disabled'});
    await page.keyboard.press('Escape');
    await page.locator('.jx-settingsDialog').waitFor({state:'hidden'});
   }
  }
  assert.deepEqual(errors,[]);
  console.log('module pages: app-only cards and plan keyboard launch; one full-width scroll viewport, wheel interaction and no overflow for eight modules plus the settings card, two layouts, three widths passed');
});

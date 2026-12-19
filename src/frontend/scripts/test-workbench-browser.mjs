import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { withWorkbenchAppFixture } from './lib/workbench-app-fixture.mjs';

await withWorkbenchAppFixture({
  name: 'workbench-browser',
  origin: 'http://127.0.0.1:5207',
}, async ({ page, origin, errors, output }) => {
  await page.locator('.jx-composerEditor').waitFor();
  await page.locator('.jx-moduleSidebar').getByText('Ordinary saved chat',{exact:true}).click();
  await page.waitForURL('**/c/ordinary');
  await page.getByText('Saved message ordinary',{exact:true}).waitFor();
  await page.reload();
  await page.getByText('Saved message ordinary',{exact:true}).waitFor();
  await page.getByRole('button',{name:'更多',exact:true}).click();
  await page.getByRole('menuitem',{name:'应用中心',exact:true}).click();
  await page.waitForURL('**/app-center');
  await page.getByRole('button',{name:/计划模式/}).click();
  await page.locator('.jx-composerEditor').waitFor();
  await page.getByText('计划模式',{exact:true}).first().waitFor();
  await page.getByRole('button',{name:'更多',exact:true}).click();
  await page.getByRole('menuitem',{name:'应用中心',exact:true}).click();
  await page.goto(origin+'/c/project-chat');
  await page.getByText('Saved message project-chat',{exact:true}).waitFor();
  await page.locator('.jx-chatTopbarProject').filter({hasText:'Research project'}).waitFor();
  await page.getByRole('button',{name:'更多',exact:true}).click();
  await page.getByRole('menuitem',{name:'应用中心',exact:true}).click();
  await page.getByRole('button',{name:/计划模式/}).click();
  await page.locator('.jx-composerEditor').waitFor();
  await page.locator('[data-panel="chat"]').getByText('Research project',{exact:true}).last().waitFor();

  await page.goto(origin+'/automation/task-one/conversations/task-chat');
  await page.getByText('Saved message task-chat',{exact:true}).waitFor();
  await page.locator('.jx-taskSidebar .jx-historyItem.active').waitFor();
  await page.goto(origin+'/projects');
  await page.locator('[data-panel="projects"]').getByText('Research project',{exact:true}).waitFor();
  // Settings is a dialog over the current page, not a panel: in-app links open it in place.
  const settingsDialog = page.locator('.jx-settingsDialog');
  await page.evaluate(()=>window.__workbench.open('/settings'));
  await settingsDialog.getByText('外观',{exact:true}).first().waitFor();
  assert.equal(new URL(page.url()).pathname,'/projects','opening settings keeps the current page address');
  await page.keyboard.press('Escape');
  await settingsDialog.waitFor({state:'hidden'});
  await page.locator('[data-panel="projects"]').getByText('Research project',{exact:true}).waitFor();
  // An old /settings link lands on home with the dialog open, replacing its history entry.
  await page.goto(origin+'/settings');
  await settingsDialog.getByText('外观',{exact:true}).first().waitFor();
  await page.waitForURL(origin+'/');
  await page.keyboard.press('Escape');
  await settingsDialog.waitFor({state:'hidden'});
  await page.goBack();
  await page.locator('[data-panel="projects"]').getByText('Research project',{exact:true}).waitFor();
  await page.evaluate(()=>window.__workbench.layout('classic'));
  await page.locator('.jx-classicShell').waitFor();
  await page.locator('.jx-classicNav').getByRole('button',{name:'定时任务',exact:true}).click();
  await page.locator('.jx-taskSidebar').getByText('Task saved chat',{exact:true}).click();
  await page.waitForURL('**/automation/task-one/conversations/task-chat');
  await page.getByText('Saved message task-chat',{exact:true}).waitFor();
  await page.evaluate(()=>window.__workbench.availability(false,true));
  await page.getByRole('button',{name:'更多',exact:true}).click();
  assert.deepEqual(await page.getByRole('menu').getByRole('menuitem').allTextContents(),['项目','站点','应用中心']);
  assert.equal(await page.locator('.jx-classicNav').getByRole('button',{name:'我的空间',exact:true}).count(),0);
  await page.keyboard.press('Escape');
  await page.evaluate(()=>window.__workbench.layout('modern'));
  await page.locator('.jx-moduleShell').waitFor();
  assert.equal(await page.getByRole('button',{name:'我的空间',exact:true}).count(),0);
  await page.evaluate(()=>{window.__workbench.permissions([]);window.__workbench.open('/automation');});
  await page.getByRole('alert').getByText('应用不存在或你没有访问权限',{exact:true}).waitFor();
  assert.equal(await page.locator('.jx-moduleRail').getByRole('button',{name:'定时任务',exact:true}).count(),0);
  await page.screenshot({path:resolve(output,'registered-workspace.png')});
  assert.deepEqual(errors,[],'registered pages have no browser runtime exceptions');
  console.log('workbench browser: real App/workspace/pages; home, recovery, project, automation, commands, old routes, both layouts (API fixtures) passed');
});

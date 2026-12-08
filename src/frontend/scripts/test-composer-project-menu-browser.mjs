// 输入框位置+项目（桌面双模式）：左段选本机/云端，右段只列该位置的项目；本机不可用时置灰；开聊后两段锁定。
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const output = resolve('node_modules/.tmp/composer-project-menu');
await mkdir(output, { recursive: true });
await build({ stdin: { contents: `
import { createRoot } from 'react-dom/client';
import { useState } from 'react';
import { ComposerProjectMenu } from './src/components/chat/ComposerProjectMenu';
import { useChatStore } from './src/stores/chatStore';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
import { registerLocalChat, registerLocalProject, setHybridDual } from './src/api';
const projects = [
  { project_id: 'c1', name: '2027 预算', kind: 'personal' },
  { project_id: 't1', name: '华东销售复盘', kind: 'team' },
  { project_id: 'l1', name: '展厅搬迁', kind: 'local' },
];
registerLocalProject('l1');
function Fixture({ chatId, messages }) {
  const [projectOpen, setProjectOpen] = useState(false);
  const chat = useChatStore(s => s.store.chats[chatId]);
  const st = useChatStore.getState();
  const state = {
    currentChatId: chatId, boundProjectId: chat?.projectId, boundProjectName: chat?.projectName || '', projects,
    projectOpen, setProjectOpen, chatSummary: { messageCount: messages, projectId: chat?.projectId },
    unbindChatProject: st.unbindChatProject, bindChatProject: st.bindChatProject,
    onPickProject: (id, name) => st.bindChatProject(chatId, id, name), fetchProjects: async () => {},
    setProjectCreateModalOpen: () => {}, isDesktopShell: true, canCreateCloudProject: true, canCreateLocalProject: true,
  };
  return <div style={{ padding: '420px 40px 40px' }}><ComposerProjectMenu state={state} /></div>;
}
const root = createRoot(document.getElementById('root'));
window.show = ({ plane = 'ready', chatId = 'draft', messages = 0, registered = false, cloud = false }) => {
  setHybridDual(true);
  if (registered) registerLocalChat(chatId);
  useChatStore.getState().setChatRunTarget(chatId, cloud ? undefined : 'local');
  useDeploymentModeStore.setState({ isDesktop: true, provisionMode: 'dual', localReady: plane !== 'starting',
    localService: { phase: plane === 'offline' ? 'error' : 'ready', message: '', progress: 0, ready: plane === 'ready' } });
  root.render(<Fixture key={chatId + plane} chatId={chatId} messages={messages} />);
};
`, resolveDir: process.cwd(), loader: 'tsx' }, outdir: output, entryNames: 'fixture', splitting: true,
bundle: true, format: 'esm', jsx: 'automatic', loader: { '.css': 'empty' }, define: { 'import.meta.env': '{}' }, logLevel: 'error' });

const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM || process.env.CHROMIUM_EXECUTABLE });
const page = await browser.newPage();
page.setDefaultTimeout(10000);
const errors = [];
page.on('pageerror', e => errors.push(e.message));
page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
await page.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN'));
await page.route('http://menu.test/**', async route => {
  const url = new URL(route.request().url());
  if (url.pathname.endsWith('.js')) return route.fulfill({ contentType: 'text/javascript', body: await readFile(resolve(output, url.pathname.slice(1))) });
  if (url.pathname.startsWith('/api/')) return route.fulfill({ json: { code: 0, data: {} } });
  return route.fulfill({ contentType: 'text/html', body: '<meta charset="utf-8"><div id="root"></div><script type="module" src="/fixture.js"></script>' });
});
const rows = (menu = '.jx-projectMenu') => page.locator(`${menu} .jx-menuItem, ${menu} .jx-menuGroup`);
const project = () => page.locator('.jx-composerCtx-item').nth(1);
const location = () => page.getByRole('button', { name: '选择位置' });
const openProjects = async () => { await project().click(); await page.locator('.jx-projectMenu').waitFor(); };
const openLocations = async () => { await location().click(); await page.locator('.jx-locationMenu').waitFor(); };
try {
  await page.goto('http://menu.test/');
  await page.waitForFunction(() => !!window.show).catch(e => { throw new Error(e.message + '\n' + errors.join('\n')); });

  await page.evaluate(() => window.show({}));
  assert.equal(await location().innerText(), '本机');
  assert.equal(await project().innerText(), '本机对话');
  await openProjects();
  assert.deepEqual(await rows().allInnerTexts(), ['本机对话', '展厅搬迁', '打开本机文件夹'], 'local side lists only local folders');
  await page.getByRole('menuitemradio', { name: '展厅搬迁' }).click();
  assert.equal(await project().innerText(), '展厅搬迁');

  await openLocations();
  assert.deepEqual(await rows('.jx-locationMenu').allInnerTexts(), ['本机', '云端']);
  await page.getByRole('menuitemradio', { name: '云端' }).click();
  assert.equal(await location().innerText(), '云端');
  assert.equal(await project().innerText(), '云端对话', 'switching location resets the project to that side\'s plain chat');
  await openProjects();
  assert.deepEqual(await rows().allInnerTexts(), ['云端对话', '我的项目', '2027 预算', '团队项目', '华东销售复盘', '新建云端项目'],
    'cloud side groups personal and team projects');
  assert.equal(await page.locator('.jx-projectMenu .lucide-users').count(), 1, 'team projects use the team icon');
  await page.getByPlaceholder('搜索项目').fill('华东');
  assert.deepEqual(await rows().allInnerTexts(), ['团队项目', '华东销售复盘'], 'search keeps group headers, hides plain chat and create');
  await page.getByRole('menuitemradio', { name: '华东销售复盘' }).click();
  assert.equal(await project().innerText(), '华东销售复盘');
  await openLocations();
  await page.getByRole('menuitemradio', { name: '本机' }).click();
  assert.equal(await project().innerText(), '本机对话', 'switching back unbinds the cloud project');

  for (const [plane, label] of [['starting', '本机服务正在启动'], ['offline', '连不上本机服务']]) {
    await page.evaluate(p => window.show({ plane: p, chatId: 'draft-' + p }), plane);
    await openProjects();
    await page.getByRole('menuitem', { name: label }).waitFor();
    assert.equal(await page.getByRole('menuitemradio', { name: '本机对话' }).isDisabled(), true, plane + ' disables local chat');
    assert.equal(await page.getByRole('menuitemradio', { name: '展厅搬迁' }).isDisabled(), true);
    assert.equal(await page.getByRole('menuitem', { name: '打开本机文件夹' }).count(), 0);
    await page.keyboard.press('Escape');
    await page.evaluate(p => window.show({ plane: p, chatId: 'cloud-' + p, cloud: true }), plane);
    await openLocations();
    assert.equal(await page.getByRole('menuitemradio', { name: label }).isDisabled(), true, plane + ' disables the local location');
    assert.equal(await page.getByRole('menuitemradio', { name: '云端' }).isDisabled(), false, plane + ' keeps the cloud location');
    await page.keyboard.press('Escape');
  }

  await page.evaluate(() => window.show({ chatId: 'started', registered: true }));
  assert.equal(await location().count(), 0, 'a started chat cannot switch location');
  assert.equal(await page.getByRole('button', { name: '选择项目' }).count(), 0, 'a started chat cannot switch project');
  assert.deepEqual(await page.getByTitle('对话开始后不可更改').allInnerTexts(), ['本机', '本机对话']);
  assert.deepEqual(errors, []);
  console.log('composer project menu: location picker, location-scoped projects, blocked local side and started-chat lock passed');
} finally { await browser.close(); }

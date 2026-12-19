// 输入框位置+项目（桌面双模式）：左段选本机/云端，右段只列该位置的项目；本机不可用时置灰；开聊后两段锁定。
import assert from 'node:assert/strict';
import { withFixturePage } from './lib/browser-harness.mjs';

const consoleErrors = [];
await withFixturePage({
  name: 'composer-project-menu', origin: 'http://menu.test', splitting: true, css: false, timeout: 10000,
  loader: { '.css': 'empty' }, extra: { logLevel: 'error' }, apiJson: { code: 0, data: {} },
  initScript: () => localStorage.setItem('jx_lang', 'zh-CN'),
  onConsole: m => { if (m.type() === 'error') consoleErrors.push(m.text()); },
  contents: `
import { createRoot } from 'react-dom/client';
import { useState } from 'react';
import { ComposerProjectMenu } from './src/components/chat/ComposerProjectMenu';
import { useChatStore } from './src/stores/chatStore';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
import { registerLocalChat, registerLocalProject, setHybridDual } from './src/api';
const projects = [{ project_id: 'c1', name: '2027 预算', kind: 'personal' }, { project_id: 't1', name: '华东销售复盘', kind: 'team' }, { project_id: 'l1', name: '展厅搬迁', kind: 'local' }];
registerLocalProject('l1');
function Fixture({ chatId, messages }) {
  const [projectOpen, setProjectOpen] = useState(false), chat = useChatStore(s => s.store.chats[chatId]), st = useChatStore.getState();
  const state = { currentChatId: chatId, boundProjectId: chat?.projectId, boundProjectName: chat?.projectName || '', projects, projectOpen, setProjectOpen, chatSummary: { messageCount: messages, projectId: chat?.projectId }, unbindChatProject: st.unbindChatProject, bindChatProject: st.bindChatProject, onPickProject: (id, name) => st.bindChatProject(chatId, id, name), fetchProjects: async () => {}, setProjectCreateModalOpen: () => {}, isDesktopShell: true, canCreateCloudProject: true, canCreateLocalProject: true };
  return <div style={{ padding: '420px 40px 40px' }}><ComposerProjectMenu state={state} /></div>;
}
const root = createRoot(document.getElementById('root'));
window.show = ({ plane = 'ready', chatId = 'draft', messages = 0, registered = false, cloud = false }) => {
  setHybridDual(true);
  if (registered) registerLocalChat(chatId);
  useChatStore.getState().setChatRunTarget(chatId, cloud ? undefined : 'local');
  useDeploymentModeStore.setState({ isDesktop: true, provisionMode: 'dual', localReady: plane !== 'starting', localService: { phase: plane === 'offline' ? 'error' : 'ready', message: '', progress: 0, ready: plane === 'ready' } });
  root.render(<Fixture key={chatId + plane} chatId={chatId} messages={messages} />);
};`,
}, async ({ page, errors }) => {
  const rows = (menu = '.jx-projectMenu') => page.locator(`${menu} .jx-menuItem, ${menu} .jx-menuGroup`);
  const project = () => page.locator('.jx-composerCtx-item').nth(1);
  const location = () => page.getByRole('button', { name: '选择位置' });
  const openProjects = async () => { await project().click(); await page.locator('.jx-projectMenu').waitFor(); };
  const openLocations = async () => { await location().click(); await page.locator('.jx-locationMenu').waitFor(); };
  await page.waitForFunction(() => !!window.show).catch(e => { throw new Error(e.message + '\n' + [...errors, ...consoleErrors].join('\n')); });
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
  assert.deepEqual(await rows().allInnerTexts(), ['云端对话', '我的项目', '2027 预算', '团队项目', '华东销售复盘', '新建云端项目'], 'cloud side groups personal and team projects');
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
    await openProjects(); await page.getByRole('menuitem', { name: label }).waitFor();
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
  assert.deepEqual([...errors, ...consoleErrors], []);
  console.log('composer project menu: location picker, location-scoped projects, blocked local side and started-chat lock passed');
});

import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { withHttpFixturePage } from './lib/browser-harness.mjs';

const opens = [];
let revision = 1;
const nativePath = ['C:', 'SynologyDrive', '一个很长的项目资料目录'.repeat(12), '报告.txt'].join('\\');

await withHttpFixturePage({
  name: 'canvas-file-header', useFixturePlugin: true, viewport: { width: 1120, height: 800 }, timeout: 10000,
  style: '*{box-sizing:border-box}body{margin:0;background:var(--color-bg-container);color:var(--color-text);font:13px Arial}nav{height:30px}main{height:calc(100vh - 30px);width:100%;display:flex}',
  contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { RightSidebarPanel } from './src/components/canvas/RightSidebarPanel';
import { useCanvasStore } from './src/stores/canvasStore';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
import './src/styles/variables.css'; import './src/styles/canvas.css';
window.canvas = useCanvasStore;
function open(local, space = false, denied = false) {
  useCanvasStore.getState().resetSidebar();
  useDeploymentModeStore.setState({ isDesktop: local, provisionMode: local ? 'local_only' : 'cloud_only', activeLocal: local });
  useCanvasStore.getState().openCanvas({ file_id: denied ? 'denied' : local ? 'native' : 'cloud', name: '报告.txt', url: space ? '/v1/myspace/content?space=personal&path=项目/报告.txt' : '/files/' + (denied ? 'denied' : local ? 'native' : 'cloud'), origin: local ? 'local' : 'cloud', ...(space ? { space: { id: 'personal', name: '项目资料', kind: 'personal', path: '项目/报告.txt', writable: true } } : {}) });
}
function Fixture() { return <><nav><button onClick={() => open(false)}>Cloud</button><button onClick={() => open(true)}>Native</button><button onClick={() => open(false, true)}>Space</button><button onClick={() => open(false, false, true)}>Denied</button></nav><main><RightSidebarPanel /></main></>; }
open(false); createRoot(document.getElementById('root')).render(<Fixture />);`,
  onRequest: async (req, res, url) => {
    const p = url.pathname, send = (json, status = 200) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(json)); };
    if (p.endsWith('/denied/location')) return send({ detail: 'Forbidden' }, 403);
    if (p.endsWith('/local-path')) return send({ path: nativePath });
    if (p.endsWith('/location')) return send({ kind: 'personal', root_name: null, relative_path: '资料/年度报告/报告.txt' });
    if (p.endsWith('/applications')) return send({ applications: [{ id: 'editor', name: 'Editor', icon: null }, { id: 'viewer', name: 'Viewer', icon: null }], default_id: 'editor', path: nativePath });
    if (p.endsWith('/open')) {
      const chunks = []; for await (const c of req) chunks.push(c);
      opens.push(JSON.parse(Buffer.concat(chunks).toString())); return send({ ok: true });
    }
    if (p.endsWith('/text')) return send({ code: 0, data: { content: 'revision ' + revision, revision: String(revision), size: 12, can_edit: true } });
    if (p === '/api/files/cloud' || p === '/api/files/native') { res.writeHead(200, { 'Content-Type': 'text/plain', 'Content-Disposition': 'attachment; filename="report.txt"' }); res.end('download bytes'); return; }
    if (p.startsWith('/icons/')) { res.writeHead(200, { 'Content-Type': 'image/svg+xml' }); res.end(await readFile(resolve('public', p.slice(1)))); return; }
    return false;
  },
}, async ({ page, errors }) => {
    const dock = page.getByRole('toolbar', { name: '文件工具' });
    const menu = async () => { await dock.getByRole('button', { name: '更多', exact: true }).click(); await page.locator('[data-file-path]').waitFor(); };
    const closeMenu = async () => { await page.keyboard.press('Escape'); await page.locator('[data-file-path]').waitFor({ state: 'hidden' }); };
    const titleIs = async title => { await menu(); await page.waitForFunction(t => document.querySelector('[data-file-path]')?.getAttribute('title') === t, title); await closeMenu(); };
    await titleIs('我的空间/资料/年度报告/报告.txt');
    const download = page.waitForEvent('download');
    await page.getByRole('link', { name: '下载 报告.txt', exact: true }).click();
    const downloaded = await download;
    assert.equal(downloaded.suggestedFilename(), 'report.txt');
    assert.equal(await downloaded.failure(), null);
    assert.equal(await readFile(await downloaded.path(), 'utf8'), 'download bytes');
    await page.getByRole('button', { name: 'Native', exact: true }).click();
    await dock.getByRole('button', { name: '打开', exact: true }).click();
    await page.waitForFunction(() => !document.querySelector('.jx-dock .ant-btn-loading'));
    assert.equal(opens.length, 1); assert.equal(opens[0].action, 'open');
    await titleIs(nativePath);
    await dock.getByRole('button', { name: '打开选项', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Viewer', exact: true }).click();
    await page.waitForFunction(() => !document.querySelector('.jx-dock .ant-btn-loading'));
    assert.equal(opens[1].application, 'viewer');
    const editor = page.getByRole('textbox', { name: '文件内容', exact: true });
    await editor.fill('dirty buffer');
    assert.equal(await dock.getByRole('button', { name: /用 Editor 打开$/ }).isEnabled(), false);
    const reload = async () => { await menu(); await page.getByRole('menuitem', { name: '重新加载' }).click(); };
    await reload(); await page.getByRole('button', { name: '取消', exact: true }).click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(await editor.inputValue(), 'dirty buffer');
    revision = 2; await reload(); await page.getByRole('button', { name: '不保存', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('textarea')?.value === 'revision 2');
    await page.getByRole('button', { name: 'Space', exact: true }).click();
    await titleIs('我的空间/项目资料/项目/报告.txt');
    await page.getByRole('button', { name: 'Denied', exact: true }).click();
    await menu(); await page.getByRole('menuitem', { name: '重新获取', exact: true }).waitFor();
    assert.equal(await page.locator('[data-file-path]').getAttribute('title'), '报告.txt');
    await closeMenu();
    assert.deepEqual(errors, []);
    console.log('File dock: logical space paths, cloud download, native application, dirty refresh guards, long path, narrow pane and permission errors passed');
});

import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { buildFixture, withPage } from './lib/browser-harness.mjs';
import { startUvicornFixture } from './lib/workbench-http-harness.mjs';
import { workbenchTestPython } from './workbench-test-python.mjs';

const root = resolve('../..'), folder = resolve(root, '.scratch/workbench-19/browser-' + Date.now()), assets = resolve(folder, 'assets');
const origin = 'http://127.0.0.1:5219';
await buildFixture({
  output: assets, loader: { '.css': 'empty' }, writeHtml: { css: false },
  contents: `
import { createRoot } from 'react-dom/client';
import { useState } from 'react';
import { DiagnosticFailure } from './src/workbench/DiagnosticFailure';
import { apiRequest } from './src/api';
function Fixture() {
  const [error, setError] = useState(null), [attempts, setAttempts] = useState(0);
  async function open() { setAttempts(n => n + 1); try { await apiRequest('/v1/workbench/applications/external:absent/launch', { method: 'POST', body: '{}' }); } catch (e) { setError(e); } }
  return <><button onClick={open}>Launch missing app</button><output aria-label="Attempts">{attempts}</output>{error && <DiagnosticFailure error={error} onRetry={open}/>}</>;
}
createRoot(document.getElementById('root')).render(<Fixture/>);`,
});
const server = await startUvicornFixture({
  python: workbenchTestPython(root), app: 'tests.features.workbench.workbench_diagnostic_http_fixture:app', port: 5219, attempts: 200,
  env: { ...process.env, PYTHONPATH: 'src/backend', AUTH_MODE: 'mock', CONFIG_TOKEN: 'wb19-http-config', DATABASE_URL: 'sqlite:///' + resolve(folder, 'db.sqlite'), STORAGE_PATH: resolve(folder, 'storage'), TMPDIR: folder, WB19_ASSET_PATH: assets },
});
try {
  await withPage({ contextOptions: { permissions: ['clipboard-read', 'clipboard-write'] } }, async ({ page, errors }) => {
    await page.goto(origin);
    await page.getByRole('button', { name: 'Launch missing app' }).click();
    await page.getByText('诊断编号：', { exact: false }).waitFor();
    const id = await page.locator('[role="alert"] code').textContent();
    assert.match(id, /^[a-f0-9]{32}$/);
    await page.getByRole('button', { name: '复制编号', exact: true }).click();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), id);
    await page.getByRole('button', { name: '重试', exact: true }).click();
    await page.getByLabel('Attempts').filter({ hasText: '2' }).waitFor();
    const headers = { Authorization: 'Bearer wb19-http-config', 'Content-Type': 'application/json' };
    const diagnostics = origin + '/api/v1/workbench/admin/diagnostics';
    const report = (await (await fetch(diagnostics, { headers })).json()).data;
    assert.ok(report.recent.some(receipt => receipt.diagnosticId === id), 'the failure the user saw is in the administrator report');
    const access = (await (await fetch(diagnostics + '?user_id=wb19-http', { headers })).json()).data;
    assert.ok(access.applications.some(item => /authorized/.test(item.permissionStatus)));
    const preview = await fetch(diagnostics + '/preview', { method: 'POST', headers, body: JSON.stringify({ declaration: { schemaVersion: '1.0.0', id: 'valid_preview', title: 'Preview', target: { kind: 'external', mode: 'browser', url: 'https://reports.example.org' } } }) });
    assert.equal(preview.status, 200);
    assert.equal((await (await fetch(origin + '/api/v1/workbench/admin/external-applications', { headers })).json()).data.items.length, 0);
    assert.deepEqual(errors, []);
    console.log('PASS WB19 real HTTP/SQLite: admin permissions, preview without writes, failure ID, clipboard, executable retry');
  });
} finally { await server.stop(); }

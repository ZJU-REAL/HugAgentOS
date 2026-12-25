import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { buildFixture, withBrowser } from './browser-harness.mjs';

export async function startUvicornFixture({ python, app, port, root = resolve('../..'), env, readyUrl, onLog, host = '127.0.0.1', attempts = 100 }) {
  // The API host registers these at startup; the fixtures mount bare routers without that host.
  const boot = `
import sys, uvicorn, features
features.register_product_tools()
features.register_package_sources()
features.register_resource_owners()
features.register_run_capabilities()
uvicorn.run(sys.argv[1], host=sys.argv[2], port=int(sys.argv[3]))`;
  // Like the pytest suite: the result must not depend on the .env of this checkout.
  const server = spawn(python, ['-c', boot, app, host, String(port)], { cwd: root, env: { ...(env ?? process.env), PYTHON_DOTENV_DISABLED: '1' }, stdio: ['ignore', 'pipe', 'pipe'] });
  let log = '';
  const append = (chunk) => { log += chunk; if (onLog) onLog(String(chunk)); };
  server.stdout.on('data', append);
  server.stderr.on('data', append);
  const url = readyUrl || `http://${host}:${port}/ready`;
  for (let n = 0; n < attempts; n++) {
    if (server.exitCode !== null) throw new Error(log);
    try {
      if ((await fetch(url)).ok) {
        return {
          server, getLog: () => log,
          stop: async () => { if (server.exitCode === null) { const done = new Promise((r) => server.once('exit', r)); server.kill('SIGTERM'); await done; } },
        };
      }
    } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }
  if (server.exitCode === null) server.kill('SIGTERM');
  throw new Error('Fixture server failed: ' + log);
}

export async function runWorkbenchPluginSuite({ python, scratchName, host, port, views = [], afterSandbox, afterProbe }) {
  const root = resolve('../..'), scratch = resolve(root, '.scratch', scratchName), output = resolve(scratch, 'browser');
  await mkdir(output, { recursive: true });
  await mkdir(resolve(scratch, 'tmp'), { recursive: true });
  const env = {
    ...process.env, PYTHONPATH: 'src/backend', AUTH_MODE: 'session', SESSION_STORE: 'memory', SESSION_COOKIE_SECURE: 'false',
    DATABASE_URL: 'sqlite:///' + resolve(scratch, 'browser-' + Date.now() + '.db'), STORAGE_PATH: resolve(scratch, 'storage'),
    TMPDIR: resolve(scratch, 'tmp'), WB07_FRONTEND: output,
  };
  const origin = `http://${host}:${port}`, serviceOrigin = `http://127.0.0.1:${port}`;
  await buildFixture({
    output, loader: { '.css': 'empty' },
    contents: `
import {createRoot} from 'react-dom/client';
import {createBrowserRouter,RouterProvider,useLocation} from 'react-router';
import {bindRouter,navigateTo} from './src/routing/navigation';
import {WorkspaceApplication} from './src/workbench/WorkspaceApplication';
import {WorkspaceRuntime} from './src/workbench/WorkspaceRuntime';
import './src/applicationWorkspaceActions';
import AppCenterPanel from './src/components/docs/AppCenterPanel';
import {useAuthStore} from './src/stores/authStore';
import {useUIStore} from './src/stores/uiStore';
import {reloadDirectory} from './src/workbench/catalog';
import {attachWorkspaceBridge} from './src/workbench/workspaceBridge';
useAuthStore.setState({authUser:{user_id:'wb07',allowed_apps:null}});
window.fixture={open:navigateTo,probe:(html,delay)=>new Promise(resolve=>{const frame=document.createElement('iframe');frame.id='protocol-probe';frame.sandbox='allow-scripts';frame.srcdoc=html;document.body.append(frame);setTimeout(()=>{const bridge=attachWorkspaceBridge(frame,{protocolVersion:'1.0.0',theme:'light',locale:'en',capabilities:['host.info'],context:{applicationKey:'probe',installId:'probe',packageRevision:'1'}},()=>resolve('ready'),code=>resolve(code));window.fixture.closeProbe=()=>{bridge.dispose();frame.remove();};},delay);}),reload:reloadDirectory,theme:()=>useUIStore.setState({themeMode:'dark'}),
 switchUser:async()=>{await fetch('/fixture/session/other',{method:'POST'});useAuthStore.setState({authUser:{user_id:'other',allowed_apps:null}})}};
function Page(){const location=useLocation();return <><WorkspaceRuntime/>{location.pathname.startsWith('/apps/')?<WorkspaceApplication/>:<AppCenterPanel/>}</>}
const router=createBrowserRouter([{path:'*',element:<Page/>}]);bindRouter(router);
createRoot(document.getElementById('root')).render(<RouterProvider router={router}/>);
`,
  });
  await writeFile(resolve(output, 'index.html'), '<div id="root"></div><script type="module" src="/fixture.js"></script>');
  const consumer = resolve(scratch, 'consumer');
  await mkdir(consumer, { recursive: true });
  await writeFile(resolve(consumer, 'package.json'), '{"private":true,"type":"module"}');
  const pack = spawnSync('npm', ['pack', '--json', '--pack-destination', consumer], { cwd: resolve(root, 'packages/workbench-sdk'), encoding: 'utf8' });
  assert.equal(pack.status, 0, pack.stdout + pack.stderr);
  const install = spawnSync('npm', ['install', '--ignore-scripts', '--offline', resolve(consumer, JSON.parse(pack.stdout)[0].filename)], { cwd: consumer, encoding: 'utf8' });
  assert.equal(install.status, 0, install.stdout + install.stderr);
  const entry = resolve(consumer, 'page.js'), pageBundle = resolve(consumer, 'page.bundle.js');
  await writeFile(entry, `
import {connect,workspaceNavigation} from '@hugagent/workbench-sdk';
(async()=>{const c=await connect();window.connection=c;window.navigation=workspaceNavigation(c);
document.querySelector('h1').textContent='SDK ready';document.querySelector('p').textContent=JSON.stringify(await c.request('host.info'));
c.onUpdate(info=>{document.querySelector('p').textContent=JSON.stringify(info);});
try{await c.request('native.invoke')}catch(e){document.querySelector('aside').textContent=e.message;}
window.addEventListener('unload',()=>c.dispose());})();
`);
  await buildFixture({ output: consumer, entryPoints: [entry], outfile: pageBundle, format: 'iife', target: 'es2022', define: {}, loader: {} });
  const zip = (html, e = 'web/index.html') => {
    const script = "from tests.features.workbench.workbench_plugin_support import package, ui_of; import json, sys; sys.stdout.buffer.write(package(html=sys.argv[1],entry=sys.argv[2],assets={'web/page.js':open(sys.argv[3]).read(),'web/style.css':'h1{color:rgb(1,2,3)}'},mutate_manifest=lambda m: ui_of(m)['applications'][0].update(views=json.loads(sys.argv[4]))))";
    const r = spawnSync(python, ['-c', script, html, e, pageBundle, JSON.stringify(views)], { cwd: root, env, maxBuffer: 2 ** 24 });
    assert.equal(r.status, 0, r.stderr?.toString() || String(r.error));
    return r.stdout;
  };
  let proc, log = '', cookie = '';
  const start = async () => {
    proc = await startUvicornFixture({ python, app: 'tests.features.workbench.workbench_routing_http_fixture:app', port, root, env, attempts: 600, readyUrl: serviceOrigin + '/ready', onLog: (c) => { log += c; } });
  };
  const stop = async () => { if (proc) await proc.stop(); };
  await withBrowser(async (browser) => {
    const page = await browser.newPage(), errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('console', (m) => { if (m.type() === 'error') log += '\nCONSOLE: ' + m.text(); });
    const login = async () => {
      cookie = (await fetch(serviceOrigin + '/fixture/session', { method: 'POST' })).headers.get('set-cookie').split(';')[0];
      const split = cookie.indexOf('=');
      await page.context().addCookies([{ name: cookie.slice(0, split), value: cookie.slice(split + 1), url: origin, httpOnly: true, sameSite: 'Lax' }]);
    };
    const upload = async (html, e) => {
      const form = new FormData(); form.append('file', new Blob([zip(html, e)]), 'plugin.zip');
      const response = await fetch(serviceOrigin + '/api/v1/plugins/import', { method: 'POST', body: form, headers: { Cookie: cookie } });
      assert.equal(response.status, 201, await response.clone().text());
      return (await response.json()).data.install_id;
    };
    const html = '<h1>Loading</h1><p></p><aside></aside><link rel="stylesheet" href="style.css"><script type="module" src="page.js"></script>';
    try {
      await start(); await login();
      const installed = await upload(html);
      const pluginKey = (await (await fetch(serviceOrigin + '/api/v1/workbench/catalog', { headers: { Cookie: cookie } })).json()).data.items.find((i) => i.binding?.installId === installed).applicationKey;
      const preferenceUrl = serviceOrigin + '/api/v1/workbench/me/navigation-preferences';
      const pinned = await fetch(preferenceUrl, { method: 'PUT', headers: { Cookie: cookie, 'Content-Type': 'application/json' }, body: JSON.stringify({ revision: 0, pinned: [pluginKey], order: [pluginKey] }) });
      assert.equal(pinned.status, 200, await pinned.clone().text());
      assert.deepEqual((await pinned.json()).data.pinned, [pluginKey]);
      await page.goto(origin);
      assert.equal(await page.evaluate(() => window.isSecureContext), false);
      assert.equal(await page.evaluate(() => typeof crypto.randomUUID), 'undefined');
      assert.equal(await page.locator('iframe').count(), 0, 'unopened pages must not run');
      await page.getByRole('button', { name: 'SDK reports', exact: true }).click();
      const frame = page.frameLocator('iframe');
      await frame.getByRole('heading', { name: 'SDK ready' }).waitFor();
      await frame.locator('p').filter({ hasText: 'installId' }).waitFor();
      const info = JSON.parse(await frame.locator('p').innerText());
      assert.equal(info.context.installId, installed);
      assert.deepEqual(Object.keys(info.context).sort(), ['applicationKey', 'executionScope', 'installId', 'instanceId', 'origin', 'packageRevision']);
      await frame.locator('aside').filter({ hasText: 'unknown_method' }).waitFor();
      assert.equal(await frame.locator('aside').innerText(), 'unknown_method');
      const limits = await page.frames()[1].evaluate(async () => {
        const c = window.connection, cancelled = new AbortController(); cancelled.abort();
        const outcome = (p) => p.then(() => 'ok', (e) => e.message);
        const cancellation = await outcome(c.request('host.info', {}, cancelled.signal));
        const size = await outcome(c.request('host.info', { text: 'x'.repeat(300000) }));
        const concurrency = await Promise.all(Array.from({ length: 9 }, () => outcome(c.request('host.info'))));
        const rate = []; for (let n = 0; n < 31; n++) rate.push(await outcome(c.request('host.info')));
        return { cancellation, size, concurrency, rate };
      });
      assert.equal(limits.cancellation, 'cancelled'); assert.equal(limits.size, 'message_too_large');
      assert.equal(limits.concurrency.filter((x) => x === 'concurrency_limit').length, 1);
      assert.ok(limits.rate.includes('rate_limited'));
      assert.equal(await page.locator('iframe').getAttribute('sandbox'), 'allow-scripts');
      await afterSandbox({ page, frame, origin, pluginKey });
      assert.equal(await page.frames()[1].evaluate(() => { try { void parent.localStorage; return 'accessible'; } catch { return 'blocked'; } }), 'blocked');
      await page.evaluate(() => window.fixture.theme());
      await frame.locator('p').filter({ hasText: '"theme":"dark"' }).waitFor();
      await page.getByRole('button', { name: '关闭', exact: true }).click();
      await page.waitForURL('**/app-center');
      await page.waitForFunction(() => !document.querySelector('iframe'));
      assert.equal(await page.locator('iframe').count(), 0);
      await stop(); await start(); await login(); await page.reload();
      assert.deepEqual((await (await fetch(preferenceUrl, { headers: { Cookie: cookie } })).json()).data.pinned, [pluginKey]);
      await page.getByRole('button', { name: 'SDK reports', exact: true }).click();
      await frame.getByRole('heading', { name: 'SDK ready' }).waitFor();
      await page.getByRole('button', { name: '关闭', exact: true }).click();
      await upload('<h1>Never ready</h1>'); await page.evaluate(() => window.fixture.reload());
      await page.getByRole('button', { name: 'SDK reports', exact: true }).click();
      await page.getByRole('alert').filter({ hasText: '应用未能加载' }).waitFor({ timeout: 12000 });
      await upload(html); await page.getByRole('button', { name: '重试', exact: true }).click();
      await frame.getByRole('heading', { name: 'SDK ready' }).waitFor();
      for (const [enabled, check] of [[false, () => page.waitForFunction(() => !document.querySelector('iframe'))], [true, async () => { assert.ok(page.url().includes('/apps/'), 'reenabling restores the same deep link'); await frame.getByRole('heading', { name: 'SDK ready' }).waitFor(); }]]) {
        await fetch(serviceOrigin + '/api/v1/plugins/installed/' + encodeURIComponent(installed) + '/enable', { method: 'PATCH', headers: { 'Content-Type': 'application/json', Cookie: cookie }, body: JSON.stringify({ enabled }) });
        await page.evaluate(() => window.fixture.reload());
        await check();
      }
      await page.evaluate(() => window.fixture.switchUser());
      await page.waitForFunction(() => !document.querySelector('iframe'));
      const probeHtml = '<h1>Loading</h1><p></p><aside></aside><script>' + (await readFile(pageBundle, 'utf8')) + '</script>';
      assert.equal(await page.evaluate((h) => window.fixture.probe(h, 500), probeHtml), 'ready');
      const probe = page.frameLocator('#protocol-probe');
      await probe.locator('p').filter({ hasText: 'installId' }).waitFor();
      assert.equal(JSON.parse(await probe.locator('p').innerText()).locale, 'en');
      await page.evaluate(() => window.fixture.closeProbe());
      await afterProbe({ page, origin });
      assert.deepEqual(errors, []);
      console.log('Real HTTP + Chromium: install, isolated readiness, bounded methods, theme, close, restart, timeout/retry, disable, account disposal passed');
    } finally { await stop(); await writeFile(resolve(scratch, 'browser-server.log'), log); }
  }, { args: [`--host-resolver-rules=MAP ${host} 127.0.0.1`, '--no-proxy-server'] });
}

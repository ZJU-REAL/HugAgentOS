// SPA serving, the boot script and the proxy route table.
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { MIME, bootScript, mimeFor, safeWebPath } from '../../../src/main/proxy/spa.ts';
import { INDEX_HTML, request, startHarness, type Harness } from './helpers.ts';

let h: Harness;
before(async () => {
  h = await startHarness();
  writeFileSync(path.join(h.webDir, 'app.js'), 'window.appLoaded=true;');
  writeFileSync(path.join(h.webDir, 'app.css'), 'body{color:red}');
  writeFileSync(path.join(h.webDir, 'viewer.wasm'), Buffer.from([0, 97, 115, 109]));
  mkdirSync(path.join(h.webDir, 'assets'));
  writeFileSync(path.join(h.webDir, 'assets', 'font.ttf'), 'ttf');
});
after(() => h.proxy.close());

test('injected SPA documents have HTML type and assets keep their type', async () => {
  for (const route of ['/', '/index.html', '/chat/123', '/settings?tab=account']) {
    for (const method of ['GET', 'HEAD']) {
      const response = await request(`${h.base}${route}`, { method });
      assert.equal(response.status, 200, route);
      assert.equal(response.headers['content-type'], 'text/html; charset=utf-8', route);
      const body = response.body.toString();
      if (method === 'HEAD') assert.equal(body, '');
      else {
        assert.ok(body.startsWith('<!doctype html><html><head></head><body><script>window.__HG_DESKTOP__='), route);
        assert.ok(body.endsWith('<div id="root"></div></body></html>'));
      }
    }
  }
  for (const [route, expected] of [['/app.js', 'javascript'], ['/app.css', 'text/css'], ['/viewer.wasm', 'application/wasm'], ['/assets/font.ttf', 'font/ttf']]) {
    const response = await request(`${h.base}${route}`);
    assert.equal(response.status, 200);
    assert.ok(String(response.headers['content-type']).includes(expected!), route);
  }
});

test('the index carries the desktop shape, the electron platform key and the SPA chrome', async () => {
  const body = (await request(`${h.base}/`)).body.toString();
  const key = h.proxy.workbenchKey!;
  assert.match(key, /^[0-9a-f]{64}$/);
  const boot = bootScript({ provisionMode: 'cloud_only', activeLocal: false, serverBase: 'http://127.0.0.1:9', localBase: 'http://127.0.0.1:9', workbenchKey: key });
  assert.ok(body.includes(boot));
  assert.ok(boot.includes('"events_socket":true'));
  assert.ok(boot.includes(`window.__HG_PLATFORM__={"key":"${key}","platform":"electron"}`));
  assert.ok(body.includes('hugagent-mac-titlebar'));
  assert.ok(body.includes(':root{--hugagent-desktop-titlebar-height:28px}'));
  // Raw index is untouched on disk.
  assert.ok(INDEX_HTML.indexOf('__HG_DESKTOP__') < 0);
});

test('boot JSON keys are sorted and "<" is escaped', () => {
  const boot = bootScript({ provisionMode: 'dual', activeLocal: true, serverBase: 'https://x/</script>', localBase: 'http://l', workbenchKey: 'k' });
  assert.equal(
    boot,
    '<script>window.__HG_DESKTOP__={"active_local":true,"events_socket":true,"local_base":"http://l","provision_mode":"dual","server_base":"https://x/\\u003c/script>"};' +
      'if(window.top===window.self)window.__HG_PLATFORM__={"key":"k","platform":"electron"};</script>',
  );
});

test('MIME table covers the frontend viewers', () => {
  for (const ext of ['.wasm', '.ttf', '.mjs', '.bcmap', '.pfb', '.txt', '.js', '.css', '.svg', '.woff2', '.json']) assert.ok(MIME[ext], ext);
  assert.equal(mimeFor('x.MJS'), 'text/javascript');
  assert.equal(mimeFor('x.unknown'), 'application/octet-stream');
});

test('paths cannot leave the web directory', async () => {
  assert.equal(safeWebPath('/web', '/%2e%2e/etc/passwd'), null);
  assert.equal(safeWebPath('/web', '/a/../../b'), null);
  assert.equal(safeWebPath('/web', '/%E0%A4%A'), null);
  assert.equal(safeWebPath('/web', '/a/./b.js'), path.join('/web', 'a', 'b.js'));
  const response = await request(`${h.base}/..%2f..%2fetc%2fpasswd`);
  assert.equal(response.headers['content-type'], 'text/html; charset=utf-8');
});

test('static files answer HEAD, ranges and conditional requests', async () => {
  const head = await request(`${h.base}/app.js`, { method: 'HEAD' });
  assert.equal(head.headers['content-length'], String('window.appLoaded=true;'.length));
  assert.equal(head.body.length, 0);
  const range = await request(`${h.base}/app.js`, { headers: { range: 'bytes=0-5' } });
  assert.equal(range.status, 206);
  assert.equal(range.body.toString(), 'window');
  const cached = await request(`${h.base}/app.js`, { headers: { 'if-modified-since': String(head.headers['last-modified']) } });
  assert.equal(cached.status, 304);
});

test('SPA and static routes refuse other methods; shell routes keep their methods', async () => {
  assert.equal((await request(`${h.base}/`, { method: 'POST' })).status, 405);
  assert.equal((await request(`${h.base}/app.js`, { method: 'DELETE' })).status, 405);
  assert.equal((await request(`${h.base}/__desktop/login`, { method: 'POST' })).status, 405);
  assert.equal((await request(`${h.base}/__desktop/setup/install`)).status, 405);
  assert.equal((await request(`${h.base}/__desktop/workbench/platform`)).status, 405);
  // Unknown /__desktop/ paths fall through to the SPA index fallback.
  assert.equal((await request(`${h.base}/__desktop/unknown`)).headers['content-type'], 'text/html; charset=utf-8');
});

test('shell pages, update page and status routes are served', async () => {
  for (const route of ['/__desktop/login', '/__desktop/init', '/__desktop/setup', '/__desktop/server-config', '/__desktop/close-confirm', '/__desktop/update-progress']) {
    const response = await request(`${h.base}${route}`);
    assert.equal(response.status, 200, route);
    assert.equal(response.headers['content-type'], 'text/html; charset=utf-8');
  }
  const update = await request(`${h.base}/__desktop/update/status`);
  assert.deepEqual(JSON.parse(update.body.toString()), { current_version: '1.0.5', available_version: null, busy: false });
  h.proxy.emit('update', { current_version: '1.0.5', available_version: '1.0.6', busy: true });
  const changed = await request(`${h.base}/__desktop/update/status`);
  assert.equal(JSON.parse(changed.body.toString()).available_version, '1.0.6');
});

test('login status is same-origin only and never cached', async () => {
  assert.equal((await request(`${h.base}/__desktop/login/status`)).status, 403);
  const response = await request(`${h.base}/__desktop/login/status`, { headers: { origin: h.origin } });
  assert.equal(response.status, 200);
  assert.equal(response.headers['cache-control'], 'no-store');
  assert.deepEqual(JSON.parse(response.body.toString()), { status: '', message: '', confirm_code: '' });
});

test('zoom goes to the shell as the menu action ids', async () => {
  assert.equal((await request(`${h.base}/__desktop/zoom/zoom_in`, { method: 'POST' })).status, 403);
  const headers = { origin: h.origin };
  assert.equal((await request(`${h.base}/__desktop/zoom/zoom_bogus`, { method: 'POST', headers })).status, 400);
  for (const action of ['zoom_in', 'zoom_out', 'zoom_reset']) {
    assert.equal((await request(`${h.base}/__desktop/zoom/${action}`, { method: 'POST', headers })).status, 204);
  }
  assert.equal((await request(`${h.base}/__desktop/zoom/zoom_in`, { headers })).status, 405);
  assert.deepEqual(h.shell.actions, ['zoom_in', 'zoom_out', 'zoom_reset']);
});

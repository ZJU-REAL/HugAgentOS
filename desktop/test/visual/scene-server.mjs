// Loopback server for visual scenes: serves a scene's shell page (as the desktop proxy renders it) and stubs
// the /__desktop status endpoints the page polls, so every shot shows one fixed state.
//   GET /__visual/<scene>[?…]          the page (query passed through to the page's own script)
//   GET /__desktop/login/status        scene.status.login
//   GET /__desktop/setup/status        scene.status.setup
//   WS  /__desktop/events/socket       one text frame with scene.status.setup, then held open
//   other /__desktop/*                 204 (sentinel navigations are not followed in captures)
import { createServer } from 'node:http';
import { OP_TEXT, acceptUpgrade, encodeFrame, rejectUpgrade } from '../../src/main/util/ws.ts';
import { renderShellPage } from './shell-pages.mjs';
import { SCENES } from './scenes.mjs';

export async function startSceneServer({ platform }) {
  let current = null; // scene of the last page request; status endpoints answer for it
  const server = createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const json = (value) => { res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }); res.end(JSON.stringify(value ?? {})); };
    if (url.pathname.startsWith('/__visual/')) {
      const scene = SCENES.find((s) => s.name === url.pathname.slice('/__visual/'.length));
      if (!scene) { res.writeHead(404); res.end(); return; }
      current = scene;
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
      res.end(renderShellPage(scene.page, { platform, ...(scene.ctx ?? {}) }));
      return;
    }
    if (url.pathname === '/__desktop/login/status') return json(current?.status?.login ?? { status: 'idle' });
    if (url.pathname === '/__desktop/setup/status') return json(current?.status?.setup ?? { phase: 'idle', supported: true });
    if (url.pathname === '/icon.png') { res.writeHead(404); res.end(); return; }
    res.writeHead(204); res.end();
  });
  const sockets = new Set();
  server.on('upgrade', (req, socket) => {
    socket.on('error', () => socket.destroy());
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
    const key = req.headers['sec-websocket-key'];
    if (new URL(req.url ?? '/', 'http://127.0.0.1').pathname !== '/__desktop/events/socket' || typeof key !== 'string') {
      return rejectUpgrade(socket, 400, 'Bad Request');
    }
    acceptUpgrade(socket, key);
    if (current?.status?.setup) socket.write(encodeFrame(OP_TEXT, Buffer.from(JSON.stringify(current.status.setup))));
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  return {
    origin: `http://127.0.0.1:${port}`,
    urlFor: (scene) => `http://127.0.0.1:${port}/__visual/${scene.name}${scene.query ?? ''}`,
    close: () => new Promise((resolve) => { for (const socket of sockets) socket.destroy(); server.closeAllConnections?.(); server.close(resolve); }),
  };
}

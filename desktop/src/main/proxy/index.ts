// Local reverse proxy: the window always loads http://127.0.0.1:<random port>, which
// serves the SPA and shell pages and forwards backend paths with the session injected.
// Route order matters: exact desktop routes, then backend forwarding, then the SPA fallback.
import http from 'node:http';
import type { Socket } from 'node:net';
import type { Duplex } from 'node:stream';
import type { ProxyDeps, ProxyHandle, StartProxy } from '../contracts/index.ts';
import { createWorkbenchPlatform } from '../workbench/index.ts';
import { menuFlags } from '../menu/app-menu.ts';
import { loadChromeAssets, platformTitlebarBlock } from './chrome.ts';
import { ProxyContext, sendJson, sendStatus, type ProxyTuning } from './context.ts';
import { StatusHub, desktopEventsSocket, setupStatus, startLocalInstall } from './events.ts';
import { isOwnHost, isProxyPath, isSameOrigin, ownOrigin } from './origin.ts';
import { loadPageTemplates, renderShellPages } from './pages.ts';
import { bootScript, injectedIndex, sendIndex, serveStatic } from './spa.ts';
import { proxyHandler } from './transport.ts';
import { resourceUpgrade } from './websocket.ts';
import { rejectUpgrade } from '../util/ws.ts';
import { HTML_TYPE, PROXY_DEFAULT_TUNING, RESOURCE_STREAM } from '../constants.ts';

const ZOOM_ACTIONS = new Set(['zoom_in', 'zoom_out', 'zoom_reset']);

type Route = { method: 'GET' | 'POST'; handle: (req: http.IncomingMessage, res: http.ServerResponse, url: URL) => void | Promise<void> };

/** null for a request target that is not a URL (`//`): new URL() throws on it. */
function requestUrl(req: http.IncomingMessage): URL | null {
  return URL.canParse(req.url ?? '/', 'http://127.0.0.1') ? new URL(req.url ?? '/', 'http://127.0.0.1') : null;
}

function sendHtml(req: http.IncomingMessage, res: http.ServerResponse, html: string): void {
  const body = Buffer.from(html);
  res.writeHead(200, { 'content-type': HTML_TYPE, 'content-length': body.length });
  res.end(req.method === 'HEAD' ? undefined : body);
}

export const startProxy: StartProxy = (deps) => startProxyWith(deps);

export async function startProxyWith(deps: ProxyDeps, tuning: Partial<ProxyTuning> = {}): Promise<ProxyHandle> {
  const ctx = new ProxyContext(deps, { ...PROXY_DEFAULT_TUNING, ...tuning });
  const hub = new StatusHub(ctx);
  const workbench = createWorkbenchPlatform({
    shell: deps.shell,
    epoch: () => deps.session.epoch.current(),
    sessionCurrent: (expected) => ctx.sessionCurrent(expected),
    onSessionChange: (listener) => deps.session.onChange(listener),
    port: () => ctx.port,
    logout: deps.logout,
    sweepMs: ctx.tuning.sweepMs,
  });

  const chrome = loadChromeAssets(deps.paths.sharedDir);
  const templates = loadPageTemplates(deps.paths.sharedDir);
  // The same flags as the native menu: the mode is fixed until the relaunch that changes it.
  const titlebarFlags = menuFlags(deps.brand.hybridOnly, deps.provisioned ? ctx.provisionMode : null, deps.brand.websiteUrl);
  // Every input is fixed at startup: render each page once.
  const pages = renderShellPages({
    templates,
    brand: deps.brand,
    pageChrome: platformTitlebarBlock(chrome, deps.chromeVariant, false, titlebarFlags),
    platformName: deps.platformName,
    serverBase: ctx.serverBase,
    activeLocal: ctx.activeLocal,
    provisionMode: ctx.provisionMode,
    initModePrefill: deps.initModePrefill,
    cloudServerBase: deps.config.cloudBase(),
    localSupported: deps.localServer.snapshot().supported,
  });
  // The SPA learns the desktop shape from the document itself: no probe, no race.
  const index = injectedIndex(
    deps.paths.webDir,
    bootScript({
      provisionMode: ctx.provisionMode,
      activeLocal: ctx.activeLocal,
      serverBase: ctx.serverBase,
      localBase: ctx.localBase,
      workbenchKey: workbench.key,
    }),
    platformTitlebarBlock(chrome, deps.chromeVariant, true, titlebarFlags),
  );

  const routes = new Map<string, Route>([
    ['/__desktop/workbench/platform', { method: 'POST', handle: (req, res) => workbench.handle(req, res) }],
    ['/__desktop/login', { method: 'GET', handle: (req, res) => sendHtml(req, res, pages.login) }],
    [
      '/__desktop/login/status',
      {
        method: 'GET',
        handle: (req, res) => {
          if (!isSameOrigin(req.headers, ctx.port)) return sendStatus(res, 403);
          const view = deps.loginView();
          sendJson(res, 200, view, { 'cache-control': 'no-store' });
        },
      },
    ],
    ['/__desktop/close-confirm', { method: 'GET', handle: (req, res) => sendHtml(req, res, pages.closeConfirm) }],
    ['/__desktop/update-progress', { method: 'GET', handle: (req, res) => sendHtml(req, res, templates.updateProgress) }],
    ['/__desktop/server-config', { method: 'GET', handle: (req, res) => sendHtml(req, res, pages.serverConfig) }],
    ['/__desktop/init', { method: 'GET', handle: (req, res) => sendHtml(req, res, pages.init) }],
    ['/__desktop/setup', { method: 'GET', handle: (req, res) => sendHtml(req, res, pages.setup) }],
    ['/__desktop/setup/status', { method: 'GET', handle: (_req, res) => setupStatus(hub, res) }],
    ['/__desktop/setup/install', { method: 'POST', handle: (req, res) => startLocalInstall(ctx, hub, req, res) }],
  ]);

  const zoom = (req: http.IncomingMessage, res: http.ServerResponse, action: string): void => {
    if (!isSameOrigin(req.headers, ctx.port)) return sendStatus(res, 403);
    if (!ZOOM_ACTIONS.has(action)) return sendStatus(res, 400);
    // Same action ids as the native menu, which maps them to zoom steps.
    deps.shell.dispatchAction(action);
    sendStatus(res, 204);
  };

  const methodNotAllowed = (res: http.ServerResponse, allow: string): void => {
    res.writeHead(405, { allow, 'content-length': 0 });
    res.end();
  };

  const dispatch = async (req: http.IncomingMessage, res: http.ServerResponse): Promise<void> => {
    const url = requestUrl(req);
    if (!url || !isOwnHost(req.headers, ctx.port)) return sendStatus(res, 400);
    const method = req.method ?? 'GET';
    const pathname = url.pathname;
    const route = routes.get(pathname);
    if (route) {
      const allowed = method === route.method || (route.method === 'GET' && method === 'HEAD');
      if (!allowed) return methodNotAllowed(res, route.method === 'GET' ? 'GET,HEAD' : 'POST');
      return route.handle(req, res, url);
    }
    const zoomMatch = /^\/__desktop\/zoom\/([^/]+)$/.exec(pathname);
    if (zoomMatch) {
      if (method !== 'POST') return methodNotAllowed(res, 'POST');
      let action: string;
      try {
        action = decodeURIComponent(zoomMatch[1]!);
      } catch {
        return sendStatus(res, 400);
      }
      return zoom(req, res, action);
    }
    if (isProxyPath(pathname)) return proxyHandler(ctx, req, res, url);
    if (pathname === '/' || pathname === '/index.html') return sendIndex(req, res, index);
    return serveStatic(req, res, deps.paths.webDir, pathname, index);
  };

  const server = http.createServer((req, res) => {
    dispatch(req, res).catch(() => {
      if (!res.headersSent) sendStatus(res, 500);
      else res.destroy();
    });
  });
  server.on('upgrade', (req: http.IncomingMessage, socket: Duplex, head: Buffer) => {
    socket.on('error', () => socket.destroy());
    const url = requestUrl(req);
    if (!url || !isOwnHost(req.headers, ctx.port)) return rejectUpgrade(socket, 400, 'Bad Request');
    if (req.method !== 'GET') return rejectUpgrade(socket, 405, 'Method Not Allowed');
    if (url.pathname === '/__desktop/events/socket') return desktopEventsSocket(ctx, hub, req, socket, url);
    if (RESOURCE_STREAM.test(url.pathname)) return resourceUpgrade(ctx, req, socket, head, url);
    rejectUpgrade(socket, 400, 'Bad Request');
  });
  server.on('clientError', (_error, socket) => socket.destroy());
  const sockets = new Set<Socket>();
  server.on('connection', (socket: Socket) => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
  });

  await new Promise<void>((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      server.off('error', reject);
      resolve();
    });
  });
  const address = server.address();
  if (address === null || typeof address === 'string') throw new Error('proxy listener has no port');
  ctx.port = address.port;
  const origin = ownOrigin(ctx.port);

  let closing: Promise<void> | null = null;
  return {
    port: ctx.port,
    origin,
    workbenchKey: workbench.key,
    emit: (event, payload) => hub.emit(event, payload),
    close(): Promise<void> {
      closing ??= new Promise<void>((resolve) => {
        hub.close();
        workbench.close();
        server.close(() => resolve());
        for (const socket of sockets) socket.destroy();
        server.closeAllConnections();
      });
      return closing;
    },
  };
}

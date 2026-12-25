// `/api/*`, `/files`, `/site`, `/applications-mcp`, `/docs/*` forwarding.
// Streams both directions, injects the session cookie (cloud) or bridge headers (local),
// passes compressed bytes through untouched and fences every response by session epoch.
// Bodies are relayed byte-for-byte (Accept-Encoding goes upstream, nothing is decoded or
// rewritten; documents only gain a CSP header), so an upstream Content-Length stays valid.
import http from 'node:http';
import https from 'node:https';
import type { SessionSnapshot } from '../contracts/index.ts';
import { sessionCookie } from '../session/cookie.ts';
import { proxyStrings } from '../strings/proxy.ts';
import { sendJson, sendText, type ProxyContext } from './context.ts';
import { DeadlineError, UploadWatch, responseHeaders } from './deadline.ts';
import { isCloudSitePath, isModuleAssetRequest, isSameOrigin, queryTargetsLocal } from './origin.ts';
import { BRIDGE_SECRET_HEADER, BRIDGE_USER_HEADER, TARGET_HEADER, WORKBENCH_KEY_HEADER } from '../constants.ts';

/** Request headers never forwarded: rewritten by us, routing markers, forgeable bridge headers. */
const DROP_REQUEST = new Set([
  'host',
  'cookie',
  'content-length',
  'connection',
  // Node frames the body itself; hop-by-hop headers stay on this hop.
  'transfer-encoding',
  'keep-alive',
  'upgrade',
  'proxy-connection',
  TARGET_HEADER,
  BRIDGE_SECRET_HEADER,
  BRIDGE_USER_HEADER,
  WORKBENCH_KEY_HEADER,
]);

/** Hop-by-hop response headers; Node frames the body itself (length or chunked). */
const DROP_RESPONSE = new Set(['connection', 'transfer-encoding', 'keep-alive']);

/** Documents that run scripts when navigated to: HTML, and XML types such as SVG and XHTML. */
const ACTIVE_DOCUMENT = /^\s*(?:text\/html|image\/svg\+xml|application\/xhtml\+xml|(?:text|application)\/xml)\b/i;
const HTML_SANDBOX = 'sandbox allow-scripts allow-forms allow-popups';
const SESSION_CHANGED = 'Desktop session changed';

/** Whether the request is routed to the local execution plane (Dual mode only). */
export function routesToLocal(ctx: ProxyContext, req: http.IncomingMessage, url: URL): boolean {
  if (!ctx.hybridLocal || isCloudSitePath(url.pathname)) return false;
  const target = req.headers[TARGET_HEADER];
  const marked = typeof target === 'string' && target.toLowerCase() === 'local';
  return marked || queryTargetsLocal(url.search.slice(1)) || url.pathname.startsWith('/api/v1/plugin-resource-assets/local/');
}

export interface Upstream {
  target: URL;
  /** The session cookie (cloud) or the bridge headers (local). */
  auth: [string, string][];
}

/** Where a request goes and the credentials it carries; throws for a base that makes no URL. */
export function upstreamFor(ctx: ProxyContext, snapshot: SessionSnapshot, url: URL, toLocal: boolean): Upstream {
  const auth: [string, string][] = [];
  if (toLocal) {
    auth.push([BRIDGE_SECRET_HEADER, ctx.bridgeSecret]);
    if (snapshot.bridgeUser !== null) auth.push([BRIDGE_USER_HEADER, snapshot.bridgeUser]);
  } else if (snapshot.token !== null) {
    auth.push(['cookie', sessionCookie(ctx.cookieName, snapshot.token)]);
  }
  const base = toLocal ? ctx.localBase : ctx.serverBase;
  return { target: new URL(`${base}${url.pathname}${url.search}`), auth };
}

function forwardedHeaders(req: http.IncomingMessage): [string, string][] {
  const out: [string, string][] = [];
  const raw = req.rawHeaders;
  for (let i = 0; i + 1 < raw.length; i += 2) {
    const name = raw[i]!;
    if (!DROP_REQUEST.has(name.toLowerCase())) out.push([name, raw[i + 1]!]);
  }
  return out;
}

function responseHeaderList(upstream: http.IncomingMessage): string[] {
  const out: string[] = [];
  const raw = upstream.rawHeaders;
  for (let i = 0; i + 1 < raw.length; i += 2) {
    if (!DROP_RESPONSE.has(raw[i]!.toLowerCase())) out.push(raw[i]!, raw[i + 1]!);
  }
  const type = upstream.headers['content-type'];
  // Upstream documents are untrusted even when routed through the loopback origin.
  if (typeof type === 'string' && ACTIVE_DOCUMENT.test(type)) out.push('content-security-policy', HTML_SANDBOX);
  return out;
}

/** Start the upstream request on the shared agents (they time out fresh connects). */
function openUpstream(
  ctx: ProxyContext,
  target: URL,
  method: string,
  headers: [string, string][],
): { request: http.ClientRequest; response: Promise<http.IncomingMessage> } {
  const transport = target.protocol === 'https:' ? https : http;
  const request = transport.request(target, {
    method,
    // Array headers keep duplicates and casing, but Node then adds no Host of its own.
    headers: [['host', target.host], ...headers].flat(),
    agent: ctx.deps.http.agentFor(target),
  } as http.RequestOptions);
  const response = new Promise<http.IncomingMessage>((resolve, reject) => {
    request.once('response', resolve);
    request.once('error', reject);
  });
  return { request, response };
}

export async function proxyHandler(ctx: ProxyContext, req: http.IncomingMessage, res: http.ServerResponse, url: URL): Promise<void> {
  const method = req.method ?? 'GET';
  if (!isSameOrigin(req.headers, ctx.port) && !isModuleAssetRequest(method, url.pathname)) {
    return sendText(res, 403, 'Cross-origin request rejected');
  }
  const toLocal = routesToLocal(ctx, req, url);
  const { session } = ctx.deps;
  const expected = session.epoch.current();
  const snapshot = session.snapshot();
  if (!ctx.sessionCurrent(expected)) return sendText(res, 409, SESSION_CHANGED);
  if (toLocal) {
    // The local backend only trusts a synced cloud identity; say why instead of a 401.
    const sync = snapshot.bridge;
    if (!sync.identity_ready || (url.pathname.endsWith('/agents/responses') && !sync.capabilities_ready)) {
      const reason = sync.error ?? proxyStrings.localSyncPending;
      return sendJson(res, 503, { code: 503, message: `${proxyStrings.localNotReadyPrefix}${reason}`, data: null });
    }
  }

  const contentLength = Number(req.headers['content-length'] ?? 0);
  const hasBody = (Number.isFinite(contentLength) && contentLength > 0) || req.headers['transfer-encoding'] !== undefined;
  let upstreamTarget: Upstream;
  try {
    upstreamTarget = upstreamFor(ctx, snapshot, url, toLocal);
  } catch (error) {
    return sendText(res, 502, `${proxyStrings.upstreamFailedPrefix}${(error as Error).message}`);
  }
  const { target } = upstreamTarget;
  const headers = [...forwardedHeaders(req), ...upstreamTarget.auth];
  let { request, response } = openUpstream(ctx, target, method, headers);
  // The server may close an idle keep-alive connection just as it is reused. Nothing was
  // answered yet and a GET is repeatable, so send it once more.
  if (!hasBody && (method === 'GET' || method === 'HEAD')) {
    response = response.catch((error: NodeJS.ErrnoException) => {
      if (!request.reusedSocket || error.code !== 'ECONNRESET' || res.destroyed) throw error;
      const retry = openUpstream(ctx, target, method, headers);
      request = retry.request;
      request.end();
      return retry.response;
    });
  }
  // The downstream response owns the upstream exchange (SSE and downloads outlive the upload).
  const abort = (): void => {
    if (!res.writableFinished) request.destroy();
  };
  res.once('close', abort);

  const upload = new UploadWatch();
  if (hasBody) {
    req.on('data', () => upload.progress());
    req.once('end', () => upload.finish());
    req.once('error', (error) => request.destroy(error));
    req.pipe(request);
  } else {
    upload.finish();
    request.end();
    req.resume();
  }

  let upstream: http.IncomingMessage;
  try {
    upstream = await responseHeaders(response, upload, ctx.tuning.headerBudgetMs);
  } catch (error) {
    request.destroy();
    if (res.headersSent || res.destroyed) return;
    if (error instanceof DeadlineError) return sendText(res, 504, proxyStrings.upstreamTimeout);
    return sendText(res, 502, `${proxyStrings.upstreamFailedPrefix}${(error as Error).message}`);
  }
  if (!ctx.sessionCurrent(expected)) {
    upstream.destroy();
    request.destroy();
    return sendText(res, 409, SESSION_CHANGED);
  }
  if (res.destroyed) {
    upstream.destroy();
    return;
  }
  try {
    res.writeHead(upstream.statusCode ?? 502, responseHeaderList(upstream));
  } catch (error) {
    upstream.destroy();
    return sendText(res, 502, `${proxyStrings.responseBuildFailedPrefix}${(error as Error).message}`);
  }
  // Each upstream chunk is written as it arrives. Streams without a length (SSE, chunked)
  // get their headers at once; a sized body sends them with its first chunk.
  const type = upstream.headers['content-type'];
  const eventStream = typeof type === 'string' && type.toLowerCase().includes('text/event-stream');
  if (eventStream || upstream.headers['content-length'] === undefined) res.flushHeaders();
  upstream.on('error', () => res.destroy());
  upstream.pipe(res);
}

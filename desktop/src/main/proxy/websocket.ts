// Resource WebSockets: same account and local/cloud routing as HTTP.
// The tunnel relays raw frames; a FrameMeter on each direction enforces the message limits
// (24 MiB from the page, 64 MiB from upstream; 16 MiB per frame).
import http from 'node:http';
import https from 'node:https';
import type { Duplex } from 'node:stream';
import { BRIDGE_SECRET_HEADER, BRIDGE_USER_HEADER, type ProxyContext } from './context.ts';
import { isSameOrigin, queryTargetsLocal } from './origin.ts';
import { FrameMeter, acceptKey, acceptUpgrade, rejectUpgrade } from './ws.ts';

export const RESOURCE_STREAM = /^\/api\/v1\/plugin-resources\/[^/]+\/stream$/;
export const MAX_CLIENT_MESSAGE = 24 * 1024 * 1024;
const MAX_UPSTREAM_MESSAGE = 64 * 1024 * 1024;

export function resourceUpgrade(ctx: ProxyContext, req: http.IncomingMessage, socket: Duplex, head: Buffer, url: URL): void {
  if (!isSameOrigin(req.headers, ctx.port)) return rejectUpgrade(socket, 403, 'Forbidden', 'Cross-origin request rejected');
  const key = req.headers['sec-websocket-key'];
  if (typeof key !== 'string' || key === '') return rejectUpgrade(socket, 400, 'Bad Request');
  const { session } = ctx.deps;
  const expected = session.epoch.current();
  const snapshot = session.snapshot();
  const local = ctx.hybridLocal && queryTargetsLocal(url.search.slice(1));
  if (local && !snapshot.bridge.identity_ready) {
    return rejectUpgrade(socket, 503, 'Service Unavailable', 'Local identity is not ready');
  }
  const base = local ? ctx.localBase : ctx.serverBase;
  let target: URL;
  try {
    target = new URL(`${base}${url.pathname}${url.search}`);
  } catch {
    return rejectUpgrade(socket, 502, 'Bad Gateway', 'Invalid upstream');
  }
  const headers: Record<string, string> = {
    connection: 'Upgrade',
    upgrade: 'websocket',
    'sec-websocket-version': '13',
    'sec-websocket-key': key,
  };
  const origin = req.headers.origin;
  if (typeof origin === 'string') headers.origin = origin;
  if (local) {
    headers[BRIDGE_SECRET_HEADER] = ctx.bridgeSecret;
    if (snapshot.bridgeUser !== null) headers[BRIDGE_USER_HEADER] = snapshot.bridgeUser;
  } else if (snapshot.token !== null) {
    headers.cookie = `${ctx.cookieName}=${snapshot.token}`;
  }
  for (const value of Object.values(headers)) {
    if (/[\r\n]/.test(value)) return rejectUpgrade(socket, 502, 'Bad Gateway');
  }

  const transport = target.protocol === 'https:' ? https : http;
  const upstreamRequest = transport.request(target, {
    method: 'GET',
    headers,
    agent: false,
    rejectUnauthorized: !ctx.insecureTls,
  } as http.RequestOptions);
  let settled = false;
  const fail = (): void => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    upstreamRequest.destroy();
    rejectUpgrade(socket, 502, 'Bad Gateway', 'WebSocket upstream unavailable');
  };
  const timer = setTimeout(fail, ctx.tuning.websocketConnectMs);
  upstreamRequest.once('error', fail);
  upstreamRequest.once('response', (response) => {
    response.resume();
    fail();
  });
  // The page left during the handshake. Its socket is half-open: 'end' is the only notice, and relay()
  // would wait for another one for ever.
  const left = (): void => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    upstreamRequest.destroy();
    socket.destroy();
  };
  socket.once('end', left);
  socket.once('close', left);
  upstreamRequest.once('upgrade', (response, peer, upstreamHead) => {
    if (settled) return peer.destroy();
    settled = true;
    clearTimeout(timer);
    if (response.headers['sec-websocket-accept'] !== acceptKey(key)) {
      peer.destroy();
      return rejectUpgrade(socket, 502, 'Bad Gateway', 'WebSocket upstream unavailable');
    }
    if (!ctx.sessionCurrent(expected)) {
      peer.destroy();
      return rejectUpgrade(socket, 409, 'Conflict');
    }
    relay(ctx, expected, socket, head, peer, upstreamHead, key);
  });
  upstreamRequest.end();
}

function relay(ctx: ProxyContext, expected: number, client: Duplex, clientHead: Buffer, peer: Duplex, upstreamHead: Buffer, key: string): void {
  let closed = false;
  let stopWatch = (): void => {};
  const close = (): void => {
    if (closed) return;
    closed = true;
    stopWatch();
    client.destroy();
    peer.destroy();
  };
  const fromClient = new FrameMeter(MAX_CLIENT_MESSAGE);
  const fromUpstream = new FrameMeter(MAX_UPSTREAM_MESSAGE);
  const forward = (meter: FrameMeter, from: Duplex, to: Duplex) => (chunk: Buffer): void => {
    if (closed) return;
    if (!meter.push(chunk)) return close();
    // A slow reader pauses the sender instead of queueing its stream in memory.
    if (!to.write(chunk)) {
      from.pause();
      to.once('drain', () => from.resume());
    }
  };
  acceptUpgrade(client, key);
  const toClient = forward(fromUpstream, peer, client);
  const toPeer = forward(fromClient, client, peer);
  if (upstreamHead.length) toClient(upstreamHead);
  if (clientHead.length) toPeer(clientHead);
  peer.on('data', toClient);
  client.on('data', toPeer);
  for (const side of [client, peer]) {
    side.once('error', close);
    side.once('close', close);
    side.once('end', close);
  }
  // Sign-out or account switch ends the stream at once.
  stopWatch = ctx.watchSession(() => {
    if (!ctx.sessionCurrent(expected)) close();
  });
  if (closed) stopWatch();
}

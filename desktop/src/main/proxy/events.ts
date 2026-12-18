// Desktop status frames: /__desktop/setup/status, /__desktop/setup/install,
// the SSE stream /__desktop/events and the same frames on /__desktop/events/socket.
// A frame is the flat SetupStatus: service fields at the top level, then shell fields.
import type http from 'node:http';
import type { Duplex } from 'node:stream';
import type { UpdateStatus } from '../contracts/index.ts';
import { sendJson, sendText, type ProxyContext } from './context.ts';
import { isSameOrigin } from './origin.ts';
import { FrameMeter, OP_CLOSE, OP_PING, OP_TEXT, acceptUpgrade, encodeFrame, rejectUpgrade } from './ws.ts';

export class StatusHub {
  readonly #ctx: ProxyContext;
  #update: UpdateStatus;
  readonly #listeners = new Set<() => void>();
  readonly #unsubscribe: (() => void)[] = [];
  /** Serialized frames [without logs, with logs], valid until the next notify. */
  readonly #frames: [string | null, string | null] = [null, null];
  #scheduled = false;

  constructor(ctx: ProxyContext) {
    this.#ctx = ctx;
    this.#update = ctx.deps.updateStatus();
    this.#unsubscribe.push(ctx.deps.localServer.subscribe(() => this.notify()));
    this.#unsubscribe.push(ctx.deps.session.onChange(() => this.notify()));
  }

  get update(): UpdateStatus {
    return this.#update;
  }

  /** ProxyHandle.emit: 'update' replaces the update field; anything else re-reads the status. */
  emit(event: string, payload: unknown): void {
    if (event === 'update' && payload && typeof payload === 'object') {
      this.#update = { ...this.#update, ...(payload as Partial<UpdateStatus>) };
    }
    this.notify();
  }

  /** Invalidate the cached frames; a burst of notifies wakes the listeners once. */
  notify(): void {
    this.#frames[0] = null;
    this.#frames[1] = null;
    if (this.#scheduled) return;
    this.#scheduled = true;
    queueMicrotask(() => {
      this.#scheduled = false;
      for (const listener of [...this.#listeners]) listener();
    });
  }

  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }

  /** Status frame, field order unchanged (service fields first). */
  status(withLogs = true): Record<string, unknown> {
    const { deps } = this.#ctx;
    const service = deps.localServer.snapshot();
    return {
      phase: service.phase,
      progress: service.progress,
      message: service.message,
      logs: withLogs ? service.logs : [],
      installed: service.installed,
      ready: service.ready,
      supported: service.supported,
      server_base: service.server_base,
      active_local: deps.activeLocal,
      current_server_base: this.#ctx.serverBase,
      local_server_base: deps.localBase,
      provision_mode: deps.provisionMode,
      has_session: deps.session.token() !== null,
      session_restoring: deps.session.restoring,
      bridge: this.#ctx.bridgeSync(),
      update: this.#update,
    };
  }

  /** `JSON.stringify(status(withLogs))`, built once per notify and shared by every subscriber. */
  frame(withLogs: boolean): string {
    const slot = withLogs ? 1 : 0;
    return (this.#frames[slot] ??= JSON.stringify(this.status(withLogs)));
  }

  close(): void {
    for (const off of this.#unsubscribe) off();
    this.#listeners.clear();
  }
}

/**
 * One subscriber: sends the hub's shared frame on every change, only when it differs from
 * the previous one. While the sink is blocked only the latest state is kept.
 */
function follow(hub: StatusHub, withLogs: boolean, send: (data: string) => boolean, onDrain: (resume: () => void) => void): () => void {
  let last: string | null = null;
  let blocked = false;
  let pending = false;
  const push = (): void => {
    if (blocked) {
      pending = true;
      return;
    }
    const data = hub.frame(withLogs);
    if (data === last) return;
    last = data;
    blocked = !send(data);
  };
  onDrain(() => {
    blocked = false;
    if (pending) {
      pending = false;
      push();
    }
  });
  const off = hub.subscribe(push);
  push();
  return off;
}

export function setupStatus(hub: StatusHub, res: http.ServerResponse): void {
  sendJson(res, 200, hub.status());
}

export function startLocalInstall(ctx: ProxyContext, hub: StatusHub, req: http.IncomingMessage, res: http.ServerResponse): void {
  if (!isSameOrigin(req.headers, ctx.port)) return sendText(res, 403, 'Cross-origin request rejected');
  // Install when needed, otherwise just start.
  ctx.deps.localServer.prepareInBackground();
  setupStatus(hub, res);
}

export function desktopEvents(ctx: ProxyContext, hub: StatusHub, req: http.IncomingMessage, res: http.ServerResponse, url: URL): void {
  const withLogs = url.searchParams.get('logs') === '1';
  res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' });
  res.flushHeaders();
  const off = follow(
    hub,
    withLogs,
    (data) => res.write(`data: ${data}\n\n`),
    (resume) => res.on('drain', resume),
  );
  // Keep-alive: an empty SSE comment every 15 s.
  const keepAlive = setInterval(() => res.write(':\n\n'), ctx.tuning.keepAliveMs);
  keepAlive.unref();
  const stop = (): void => {
    off();
    clearInterval(keepAlive);
  };
  res.once('close', stop);
  req.once('error', stop);
}

/** The same frames over a WebSocket (no HTTP/1.1 connection slot taken). */
export function desktopEventsSocket(ctx: ProxyContext, hub: StatusHub, req: http.IncomingMessage, socket: Duplex): void {
  // Pages of any site may open a WebSocket here: only this window's own page may listen.
  if (!isSameOrigin(req.headers, ctx.port)) {
    return rejectUpgrade(socket, 403, 'Forbidden', 'Cross-origin request rejected');
  }
  const key = req.headers['sec-websocket-key'];
  if (typeof key !== 'string' || key === '') return rejectUpgrade(socket, 400, 'Bad Request');
  acceptUpgrade(socket, key);
  let closed = false;
  const stopFns: (() => void)[] = [];
  const close = (): void => {
    if (closed) return;
    closed = true;
    for (const stop of stopFns) stop();
    socket.end();
  };
  const meter = new FrameMeter(
    64 * 1024 * 1024,
    (frame) => {
      if (frame.opcode === OP_CLOSE) {
        socket.write(encodeFrame(OP_CLOSE));
        close();
      }
    },
  );
  socket.on('data', (chunk: Buffer) => {
    if (!meter.push(chunk)) close();
  });
  socket.once('error', close);
  socket.once('close', close);
  stopFns.push(
    follow(
      hub,
      false,
      (data) => socket.write(encodeFrame(OP_TEXT, Buffer.from(data))),
      (resume) => socket.on('drain', resume),
    ),
  );
  // Finds a page that went away without closing, like the SSE keep-alive.
  const ping = setInterval(() => socket.write(encodeFrame(OP_PING)), ctx.tuning.keepAliveMs);
  ping.unref();
  stopFns.push(() => clearInterval(ping));
}

// Loopback WebSocket endpoint for browser workers. The URL carries a per-launch token and is handed
// to the local server only; there is no /json discovery, browser pages cannot connect (Origin), and
// DNS rebinding is refused by the Host check.
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { createServer, type IncomingMessage } from 'node:http';
import type { AddressInfo } from 'node:net';
import type { Duplex } from 'node:stream';
import { FrameReader, acceptUpgrade, encodeFrame, rejectUpgrade } from '../util/ws.ts';
import { CdpConnection, parseMessage } from './connection.ts';
import { createPathGuard } from './paths.ts';
import { type BrowserBackend, type BrowserHostLimits } from './types.ts';
import { BROWSER_HOST_DEFAULT_LIMITS, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG, OP_TEXT } from '../constants.ts';

export interface BrowserHost {
  /** ws://127.0.0.1:<port>/devtools/browser/<token> */
  readonly endpoint: string;
  readonly connections: () => number;
  close(): Promise<void>;
}

export interface BrowserHostOptions {
  backend: BrowserBackend;
  /** Roots downloads may be written to. */
  allowedRoots: string[];
  limits?: Partial<BrowserHostLimits>;
  log?: (message: string) => void;
}

function sameToken(candidate: string, token: string): boolean {
  const a = Buffer.from(candidate);
  const b = Buffer.from(token);
  return a.length === b.length && timingSafeEqual(a, b);
}

export async function startBrowserHost(options: BrowserHostOptions): Promise<BrowserHost> {
  const limits = { ...BROWSER_HOST_DEFAULT_LIMITS, ...options.limits };
  const guard = createPathGuard(options.allowedRoots);
  const token = randomBytes(32).toString('hex');
  const prefix = '/devtools/browser/';
  const open = new Set<{ socket: Duplex; connection: CdpConnection }>();
  const server = createServer((_req, res) => {
    res.writeHead(404, { connection: 'close' }).end();
  });

  const accept = (req: IncomingMessage, socket: Duplex): void => {
    // First of all: an unhandled reset, even of a rejected connection, would reach the whole shell.
    socket.on('error', () => socket.destroy());
    const port = (server.address() as AddressInfo).port;
    const url = req.url ?? '';
    const valid = url.startsWith(prefix) && sameToken(url.slice(prefix.length), token)
      && !req.headers.origin && req.headers.host === `127.0.0.1:${port}`
      && String(req.headers.upgrade).toLowerCase() === 'websocket' && typeof req.headers['sec-websocket-key'] === 'string';
    if (!valid) return rejectUpgrade(socket, 403, 'Forbidden');
    if (open.size >= limits.connections) return rejectUpgrade(socket, 503, 'Service Unavailable');
    acceptUpgrade(socket, req.headers['sec-websocket-key'] as string);
    const write = (opcode: number, payload?: Buffer): void => {
      if (socket.destroyed) return;
      socket.write(encodeFrame(opcode, payload));
      // A client that stopped reading must not fill the shell's memory.
      if (socket.writableLength > limits.unreadBytes) socket.destroy();
    };
    const connection = new CdpConnection(options.backend, (message) => write(OP_TEXT, Buffer.from(JSON.stringify(message))), limits, { downloads: guard });
    const entry = { socket, connection };
    open.add(entry);
    const reader = new FrameReader(limits.messageBytes);
    // Commands are dispatched in arrival order but answered as they finish, as Chrome does:
    // a click waiting on alert() must not hold back the Page.handleJavaScriptDialog that ends it.
    let ended = false;
    const end = (): void => {
      if (ended) return;
      ended = true;
      open.delete(entry);
      void connection.close().catch(() => {});
      if (!socket.destroyed) socket.destroy();
    };
    socket.on('data', (chunk: Buffer) => {
      const frames = reader.push(chunk);
      if (!frames) return end();
      for (const { opcode, payload } of frames) {
        if (opcode === OP_TEXT || opcode === OP_BINARY) {
          const message = parseMessage(payload.toString('utf8'));
          if (!message) return end();
          void connection.handle(message);
        } else if (opcode === OP_PING) write(OP_PONG, payload);
        else if (opcode === OP_CLOSE) {
          write(OP_CLOSE);
          return end();
        }
      }
    });
    socket.on('close', end);
  };

  server.on('upgrade', (req, socket, head: Buffer) => {
    accept(req, socket);
    if (head.length && !socket.destroyed) socket.unshift(head);
  });
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve());
  });
  const port = (server.address() as AddressInfo).port;
  options.log?.(`browser host listening on 127.0.0.1:${port}`);
  return {
    endpoint: `ws://127.0.0.1:${port}${prefix}${token}`,
    connections: () => open.size,
    async close() {
      const closing = [...open].map(({ socket, connection }) => {
        socket.destroy();
        return connection.close();
      });
      open.clear();
      await Promise.all(closing);
      await new Promise<void>((resolve) => server.close(() => resolve()));
    },
  };
}

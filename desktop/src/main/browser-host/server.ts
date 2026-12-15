// Loopback WebSocket endpoint for browser workers. The URL carries a per-launch token and is handed
// to the local server only; there is no /json discovery, browser pages cannot connect (Origin), and
// DNS rebinding is refused by the Host check.
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { createServer, type IncomingMessage } from 'node:http';
import type { AddressInfo } from 'node:net';
import type { Duplex } from 'node:stream';
import { acceptUpgrade, encodeFrame, OP_CLOSE, OP_PING, OP_PONG, OP_TEXT, rejectUpgrade } from '../proxy/ws.ts';
import { CdpConnection, parseMessage } from './connection.ts';
import { createPathGuard } from './paths.ts';
import { DEFAULT_LIMITS, type BrowserBackend, type BrowserHostLimits } from './types.ts';

const OP_CONTINUATION = 0x0;
const OP_BINARY = 0x2;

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

/** Client frames are masked; returns complete messages, or null when the stream is invalid. */
export class FrameReader {
  #chunks: Buffer[] = [];
  #buffered = 0;
  /** Bytes the next step needs, so a large frame is joined once and not once per chunk. */
  #need = 2;
  #parts: Buffer[] = [];
  #size = 0;
  #opcode = 0;
  readonly #max: number;

  constructor(max: number) {
    this.#max = max;
  }

  push(chunk: Buffer): Array<{ opcode: number; payload: Buffer }> | null {
    this.#chunks.push(chunk);
    this.#buffered += chunk.length;
    const out: Array<{ opcode: number; payload: Buffer }> = [];
    if (this.#buffered < this.#need) return out;
    let b = this.#chunks.length === 1 ? chunk : Buffer.concat(this.#chunks);
    for (;;) {
      const need = this.#frame(b, out);
      if (need === null) return null;
      if (need > 0) {
        this.#need = need;
        break;
      }
      b = b.subarray(this.#taken);
    }
    this.#chunks = b.length ? [b] : [];
    this.#buffered = b.length;
    return out;
  }

  #taken = 0;

  /** Reads one frame: 0 when it did (#taken bytes), the bytes it needs, or null when it is invalid. */
  #frame(b: Buffer, out: Array<{ opcode: number; payload: Buffer }>): number | null {
    if (b.length < 2) return 2;
    const fin = (b[0]! & 0x80) !== 0;
    const opcode = b[0]! & 0x0f;
    // Client frames are masked, and no extension that uses the reserved bits was negotiated.
    if ((b[1]! & 0x80) === 0 || (b[0]! & 0x70) !== 0) return null;
    let length = b[1]! & 0x7f;
    let offset = 2;
    if (length === 126) {
      if (b.length < 4) return 4;
      length = b.readUInt16BE(2);
      offset = 4;
    } else if (length === 127) {
      if (b.length < 10) return 10;
      const big = b.readBigUInt64BE(2);
      if (big > BigInt(this.#max)) return null;
      length = Number(big);
      offset = 10;
    }
    if (length > this.#max) return null;
    if (b.length < offset + 4 + length) return offset + 4 + length;
    const payload = unmask(b.subarray(offset + 4, offset + 4 + length), b.subarray(offset, offset + 4));
    this.#taken = offset + 4 + length;
    if (opcode >= 0x8) {
      if (!fin || length > 125) return null;
      out.push({ opcode, payload });
      return 0;
    }
    // A continuation needs a message to continue; a new message needs the last one finished.
    if ((opcode === OP_CONTINUATION) !== (this.#opcode !== 0)) return null;
    if (opcode !== OP_CONTINUATION) this.#opcode = opcode;
    this.#size += payload.length;
    if (this.#size > this.#max) return null;
    this.#parts.push(payload);
    if (fin) {
      out.push({ opcode: this.#opcode, payload: Buffer.concat(this.#parts) });
      this.#parts = [];
      this.#size = 0;
      this.#opcode = 0;
    }
    return 0;
  }
}

function unmask(data: Buffer, mask: Buffer): Buffer {
  const out = Buffer.allocUnsafe(data.length);
  const m0 = mask[0]!, m1 = mask[1]!, m2 = mask[2]!, m3 = mask[3]!;
  let i = 0;
  for (; i + 4 <= data.length; i += 4) {
    out[i] = data[i]! ^ m0;
    out[i + 1] = data[i + 1]! ^ m1;
    out[i + 2] = data[i + 2]! ^ m2;
    out[i + 3] = data[i + 3]! ^ m3;
  }
  for (; i < data.length; i++) out[i] = data[i]! ^ mask[i % 4]!;
  return out;
}

function sameToken(candidate: string, token: string): boolean {
  const a = Buffer.from(candidate);
  const b = Buffer.from(token);
  return a.length === b.length && timingSafeEqual(a, b);
}

export async function startBrowserHost(options: BrowserHostOptions): Promise<BrowserHost> {
  const limits = { ...DEFAULT_LIMITS, ...options.limits };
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

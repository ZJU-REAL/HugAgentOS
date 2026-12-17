// Render endpoint for skill scripts. They call Playwright's chromium.launch(); the runtime's
// "headless shell" is a relay (desktop/scripts/render-relay.py) that connects here over a Unix
// socket and speaks Playwright's own pipe framing (JSON messages ended by NUL).
//
// The relay runs inside the command's OS sandbox, and so does every file and network load:
// the pages' file:, http: and https: requests come back to it as {hugagentRelay} messages, it
// answers them with the sandbox's own permissions, and nothing else leaves a render page.
// An answer is a {hugagentReply} message and then `length` raw bytes of body.
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer, type Socket } from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { CdpConnection, parseMessage } from './connection.ts';
import { type BrowserBackend, type BrowserHostLimits, type RelayRequest, type RelayResponse } from './types.ts';
import { BROWSER_HOST_DEFAULT_LIMITS } from '../constants.ts';

/** A page asks for all its images at once; each waiting load is only its request. */
const MAX_PENDING_LOADS = 4096;
const MAX_BODY = 256 * 1024 * 1024;

export interface RenderHost {
  /** Unix socket path; its directory is private to this user. */
  readonly socketPath: string;
  readonly connections: () => number;
  close(): Promise<void>;
}

export interface RenderHostOptions {
  backend: BrowserBackend;
  limits?: Partial<BrowserHostLimits>;
  log?: (message: string) => void;
}

/** Raw bytes that follow a message, and who takes them. */
export interface RawBody {
  length: number;
  take(body: Buffer): void;
}

/** Splits a byte stream into NUL-terminated messages; `onText` may claim raw bytes after its message. */
export class PipeReader {
  #parts: Buffer[] = [];
  #size = 0;
  #body: RawBody | null = null;
  readonly #max: number;
  readonly #onText: (text: string) => RawBody | void;

  constructor(max: number, onText: (text: string) => RawBody | void) {
    this.#max = max;
    this.#onText = onText;
  }

  /** False once a message exceeds the limit. */
  push(chunk: Buffer): boolean {
    let rest = chunk;
    while (rest.length) {
      const end = this.#body ? this.#body.length - this.#size : rest.indexOf(0);
      if (end === -1 || end > rest.length) {
        this.#parts.push(rest);
        this.#size += rest.length;
        return this.#body !== null || this.#size <= this.#max;
      }
      this.#parts.push(rest.subarray(0, end));
      const data = this.#parts.length === 1 ? this.#parts[0]! : Buffer.concat(this.#parts);
      const body = this.#body;
      this.#parts = [];
      this.#size = 0;
      this.#body = null;
      rest = rest.subarray(body ? end : end + 1);
      if (body) body.take(data);
      else {
        const next = this.#onText(data.toString('utf8'));
        if (next?.length) this.#body = next;
        else next?.take(Buffer.alloc(0));
      }
    }
    return true;
  }
}

/** The relay's answer to one load, checked: it comes from inside the command's sandbox. */
function parseReply(message: Record<string, unknown>): Omit<RelayResponse, 'body'> & { length: number } | null {
  const { status, headers, length } = message;
  if (typeof status !== 'number' || !Array.isArray(headers) || !Number.isSafeInteger(length)) return null;
  if ((length as number) < 0 || (length as number) > MAX_BODY) return null;
  return { status, headers: headers as Array<[string, string]>, length: length as number };
}

function serve(socket: Socket, options: RenderHostOptions, limits: BrowserHostLimits, onEnd: () => void): void {
  const write = (message: unknown): void => {
    if (socket.destroyed) return;
    socket.write(JSON.stringify(message) + '\0');
    // A client that stopped reading must not fill the shell's memory.
    if (socket.writableLength > limits.unreadBytes) socket.destroy();
  };
  const pending = new Map<number, { resolve: (r: RelayResponse) => void; reject: (e: Error) => void }>();
  let next = 0;
  const relay = (request: RelayRequest): Promise<RelayResponse> => new Promise((resolve, reject) => {
    if (socket.destroyed) return reject(new Error('render client gone'));
    if (pending.size >= MAX_PENDING_LOADS) return reject(new Error('too many pending loads'));
    const id = ++next;
    pending.set(id, { resolve, reject });
    write({ hugagentRelay: id, request });
  });
  const connection = new CdpConnection(options.backend, write, limits, { relay });
  const answer = (id: number, message: Record<string, unknown>): RawBody | void => {
    const reply = 'error' in message ? null : parseReply(message);
    // Without a length the bytes that follow cannot be told from messages.
    if (!reply && !('error' in message)) return end();
    const load = pending.get(id);
    pending.delete(id);
    if (!reply) return load?.reject(new Error(String(message.error)));
    const { status, headers, length } = reply;
    return { length, take: (body) => load?.resolve({ status, headers, body }) };
  };
  const reader = new PipeReader(limits.messageBytes, (text) => {
    const message = parseMessage(text) as Record<string, unknown> | null;
    if (!message) return end();
    if (typeof message.hugagentReply === 'number') return answer(message.hugagentReply, message);
    // Dispatched in order, answered as they finish (see server.ts).
    void connection.handle(message);
  });
  let ended = false;
  const end = (): void => {
    if (ended) return;
    ended = true;
    for (const { reject } of pending.values()) reject(new Error('render client gone'));
    pending.clear();
    void connection.close().catch(() => {});
    socket.destroy();
    onEnd();
  };
  socket.on('data', (chunk: Buffer) => {
    if (!ended && !reader.push(chunk)) end();
  });
  socket.on('close', end);
  socket.on('error', end);
}

export async function startRenderHost(options: RenderHostOptions): Promise<RenderHost> {
  const limits = { ...BROWSER_HOST_DEFAULT_LIMITS, ...options.limits };
  // mkdtemp creates the directory 0700: only this user can reach the socket inside it.
  const dir = mkdtempSync(path.join(os.tmpdir(), 'hugagent-render-'));
  const socketPath = path.join(dir, 'render.sock');
  // The shell leaves through app.exit(), which closes no host: remove the directory with the process.
  const remove = (): void => rmSync(dir, { recursive: true, force: true });
  process.once('exit', remove);
  const open = new Set<Socket>();
  const server = createServer((socket) => {
    if (open.size >= limits.connections) {
      socket.destroy();
      return;
    }
    open.add(socket);
    serve(socket, options, limits, () => open.delete(socket));
  });
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject);
    server.listen(socketPath, () => resolve());
  });
  options.log?.(`render host listening on ${socketPath}`);
  return {
    socketPath,
    connections: () => open.size,
    async close() {
      for (const socket of open) socket.destroy();
      open.clear();
      await new Promise<void>((resolve) => server.close(() => resolve()));
      process.removeListener('exit', remove);
      remove();
    },
  };
}

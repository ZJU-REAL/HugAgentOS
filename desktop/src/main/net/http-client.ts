// Shared HTTP client: optional insecure TLS (insecure_tls), no proxy, 10 s connect timeout.
// No overall timeout on the client (it also carries proxied streams); bounded calls pass
// `timeoutMs`, which covers connect, headers and the whole body.
// Node's http/https agents never consult system or env proxies.
import http from 'node:http';
import https from 'node:https';
import type net from 'node:net';
import { STATUS_CODES } from 'node:http';
import { sessionStrings } from '../strings/session.ts';

/** TCP + TLS establishment. */
export const CONNECT_TIMEOUT_MS = 10_000;
/** One bounded cloud request/response. */
export const CLOUD_REQUEST_TIMEOUT_MS = 15_000;
const DEFAULT_MAX_RESPONSE_BYTES = 16 * 1024 * 1024;

export type HttpErrorKind = 'connect-timeout' | 'timeout' | 'network' | 'too-large' | 'aborted';

export class HttpError extends Error {
  readonly kind: HttpErrorKind;
  constructor(kind: HttpErrorKind, message: string) {
    super(message);
    this.kind = kind;
    this.name = 'HttpError';
  }
}

export interface HttpRequestOptions {
  method?: string;
  headers?: Record<string, string>;
  body?: string | Buffer | null;
  /** Serialized as the body with content-type application/json. */
  json?: unknown;
  /** Total budget; omitted = unbounded after connect. */
  timeoutMs?: number;
  signal?: AbortSignal;
  maxResponseBytes?: number;
}

export interface HttpResponse {
  readonly status: number;
  readonly ok: boolean;
  readonly headers: http.IncomingHttpHeaders;
  readonly body: Buffer;
  text(): string;
  /** Throws on invalid JSON. */
  json<T = unknown>(): T;
}

export interface HttpClient {
  readonly insecureTls: boolean;
  request(url: string, options?: HttpRequestOptions): Promise<HttpResponse>;
  /** The keep-alive agent with the connect timeout, for streaming callers (proxy/). */
  agentFor(url: string | URL): http.Agent;
  destroy(): void;
}

/** Status line text as shown in error messages: "404 Not Found". */
export function formatStatus(status: number): string {
  const reason = STATUS_CODES[status];
  return reason ? `${status} ${reason}` : `${status} <unknown status code>`;
}

/**
 * The `data` member of a cloud JSON envelope `{ data }`: undefined when the body is not an
 * object or has no `data`, an empty record when `data` is not a plain object.
 */
export function envelopeData(body: unknown): Record<string, unknown> | undefined {
  if (body === null || typeof body !== 'object' || !('data' in body)) return undefined;
  const data = (body as { data: unknown }).data;
  return data !== null && typeof data === 'object' && !Array.isArray(data) ? (data as Record<string, unknown>) : {};
}

function armConnectTimeout(socket: net.Socket, readyEvent: 'connect' | 'secureConnect', timeoutMs: number): void {
  const timer = setTimeout(() => {
    socket.destroy(new HttpError('connect-timeout', `connect timed out after ${timeoutMs} ms`));
  }, timeoutMs);
  timer.unref?.();
  const clear = () => clearTimeout(timer);
  socket.once(readyEvent, clear);
  socket.once('close', clear);
}

class TimedHttpAgent extends http.Agent {
  readonly connectTimeoutMs: number;
  constructor(options: http.AgentOptions, connectTimeoutMs: number) {
    super(options);
    this.connectTimeoutMs = connectTimeoutMs;
  }
  // Only freshly created sockets are timed; reused keep-alive sockets are already connected.
  override createConnection(...args: Parameters<http.Agent['createConnection']>): ReturnType<http.Agent['createConnection']> {
    const socket = super.createConnection(...args);
    if (socket) armConnectTimeout(socket as net.Socket, 'connect', this.connectTimeoutMs);
    return socket;
  }
}

class TimedHttpsAgent extends https.Agent {
  readonly connectTimeoutMs: number;
  constructor(options: https.AgentOptions, connectTimeoutMs: number) {
    super(options);
    this.connectTimeoutMs = connectTimeoutMs;
  }
  override createConnection(...args: Parameters<https.Agent['createConnection']>): ReturnType<https.Agent['createConnection']> {
    const socket = super.createConnection(...args);
    if (socket) armConnectTimeout(socket as net.Socket, 'secureConnect', this.connectTimeoutMs);
    return socket;
  }
}

export interface HttpClientOptions {
  insecureTls?: boolean;
  connectTimeoutMs?: number;
}

export function createHttpClient(options: HttpClientOptions = {}): HttpClient {
  const insecureTls = options.insecureTls ?? false;
  const connectTimeoutMs = options.connectTimeoutMs ?? CONNECT_TIMEOUT_MS;
  const httpAgent = new TimedHttpAgent({ keepAlive: true }, connectTimeoutMs);
  const httpsAgent = new TimedHttpsAgent({ keepAlive: true, rejectUnauthorized: !insecureTls }, connectTimeoutMs);
  const agentFor = (url: string | URL): http.Agent =>
    (typeof url === 'string' ? new URL(url) : url).protocol === 'https:' ? httpsAgent : httpAgent;

  function request(url: string, opts: HttpRequestOptions = {}): Promise<HttpResponse> {
    const parsed = new URL(url);
    const transport = parsed.protocol === 'https:' ? https : http;
    const headers: Record<string, string | number> = { ...(opts.headers ?? {}) };
    let body: Buffer | null = null;
    if (opts.json !== undefined) {
      body = Buffer.from(JSON.stringify(opts.json));
      if (!Object.keys(headers).some((k) => k.toLowerCase() === 'content-type')) headers['content-type'] = 'application/json';
    } else if (opts.body !== undefined && opts.body !== null) {
      body = Buffer.isBuffer(opts.body) ? opts.body : Buffer.from(opts.body);
    }
    if (body) headers['content-length'] = body.length;
    const maxBytes = opts.maxResponseBytes ?? DEFAULT_MAX_RESPONSE_BYTES;

    return new Promise<HttpResponse>((resolve, reject) => {
      let settled = false;
      let deadline: NodeJS.Timeout | undefined;
      const finish = (error: Error | null, response?: HttpResponse) => {
        if (settled) return;
        settled = true;
        if (deadline) clearTimeout(deadline);
        if (error) reject(error);
        else resolve(response as HttpResponse);
      };
      const req = transport.request(
        parsed,
        { method: opts.method ?? 'GET', headers, agent: agentFor(parsed), signal: opts.signal },
        (res) => {
          const chunks: Buffer[] = [];
          let received = 0;
          const fail = (error: Error) => {
            finish(error);
            res.destroy();
            req.destroy();
          };
          res.on('error', (error) => fail(new HttpError('network', error.message)));
          res.on('aborted', () => fail(new HttpError('network', 'HTTP response aborted')));
          res.on('close', () => {
            if (!res.complete) fail(new HttpError('network', 'HTTP response closed before completion'));
          });
          if (Number(res.headers['content-length']) > maxBytes) {
            fail(new HttpError('too-large', 'HTTP response exceeds size limit'));
            return;
          }
          res.on('data', (chunk: Buffer) => {
            received += chunk.length;
            if (received > maxBytes) fail(new HttpError('too-large', 'HTTP response exceeds size limit'));
            else chunks.push(chunk);
          });
          res.on('end', () => {
            const status = res.statusCode ?? 0;
            const buffer = Buffer.concat(chunks, received);
            finish(null, {
              status,
              ok: status >= 200 && status < 300,
              headers: res.headers,
              body: buffer,
              text: () => buffer.toString('utf8'),
              json: <T>() => JSON.parse(buffer.toString('utf8')) as T,
            });
          });
        },
      );
      req.on('error', (error) => {
        if (error instanceof HttpError) finish(error);
        else if (error.name === 'AbortError') finish(new HttpError('aborted', error.message));
        else finish(new HttpError('network', error.message));
      });
      if (opts.timeoutMs !== undefined) {
        deadline = setTimeout(() => {
          const error = new HttpError('timeout', sessionStrings.requestTimedOut);
          finish(error);
          req.destroy(error);
        }, opts.timeoutMs);
        deadline.unref?.();
      }
      req.end(body ?? undefined);
    });
  }

  return {
    insecureTls,
    request,
    agentFor,
    destroy() {
      httpAgent.destroy();
      httpsAgent.destroy();
    },
  };
}

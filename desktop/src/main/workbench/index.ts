// POST /__desktop/workbench/platform: native operations behind a
// host-only bootstrap key. Never returns paths. Native dialogs go through ShellHost.
import type { IncomingHttpHeaders, IncomingMessage, ServerResponse } from 'node:http';
import path from 'node:path';
import type { ShellHost } from '../contracts/index.ts';
import { sendJson } from '../proxy/context.ts';
import { ownOrigin } from '../proxy/origin.ts';
import { proxyStrings } from '../strings/proxy.ts';
import { WorkbenchError, randomKey, readSnapshot, writeAtomically } from './files.ts';
import { WORKBENCH_FILE_MAX_BYTES, WORKBENCH_KEY_HEADER } from '../constants.ts';

const BODY_LIMIT = 12 * 1024 * 1024;
const GRANT_TTL_MS = 600_000;
const CANCEL_TTL_MS = 120_000;
const OP_BUDGET_MS = 120_000;
const NO_STORE = { 'cache-control': 'no-store' };

export interface WorkbenchDeps {
  shell: ShellHost;
  /** Current session epoch. */
  epoch(): number;
  /** `matches(expected) && isActive()`. */
  sessionCurrent(expected: number): boolean;
  onSessionChange(listener: () => void): () => void;
  /** The proxy's bound port (the only accepted Origin). */
  port(): number;
  logout: () => Promise<void>;
  sweepMs?: number;
  readFile?: (file: string) => Promise<Buffer>;
}

export interface WorkbenchInput {
  op: string;
  requestId: string;
  url: string;
  handle: string;
  name: string;
  content: string;
}

interface Grant {
  epoch: number;
  created: number;
  bytes: Buffer;
}

export interface WorkbenchPlatform {
  readonly key: string;
  handle(req: IncomingMessage, res: ServerResponse): Promise<void>;
  operate(epoch: number, input: WorkbenchInput): Promise<unknown>;
  close(): void;
}

/** Exact Origin of this listener, same-origin fetch, the bootstrap key and a JSON body. */
export function permitted(headers: IncomingHttpHeaders, port: number, key: string): boolean {
  return (
    headers.origin === ownOrigin(port) &&
    headers['sec-fetch-site'] === 'same-origin' &&
    headers[WORKBENCH_KEY_HEADER] === key &&
    headers['content-type'] === 'application/json'
  );
}

const FIELDS = ['op', 'requestId', 'url', 'handle', 'name', 'content'] as const;

/** Unknown fields are rejected, `op` required, the rest default to "". */
export function parseInput(value: unknown): WorkbenchInput | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (Object.keys(record).some((key) => !(FIELDS as readonly string[]).includes(key))) return null;
  const input: WorkbenchInput = { op: '', requestId: '', url: '', handle: '', name: '', content: '' };
  if (typeof record.op !== 'string') return null;
  for (const field of FIELDS) {
    const item = record[field];
    if (item === undefined) continue;
    if (typeof item !== 'string') return null;
    input[field] = item;
  }
  return input;
}

const BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;
const BASE64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

/** base64 STANDARD: padded, canonical (the padding bits of the final quantum are zero). */
export function decodeBase64(content: string): Buffer | null {
  if (!BASE64.test(content)) return null;
  if (content.endsWith('==')) {
    if ((BASE64_ALPHABET.indexOf(content[content.length - 3]!) & 0b1111) !== 0) return null;
  } else if (content.endsWith('=')) {
    if ((BASE64_ALPHABET.indexOf(content[content.length - 2]!) & 0b11) !== 0) return null;
  }
  return Buffer.from(content, 'base64');
}

export function validFileName(name: string): boolean {
  return !(
    name.trim() === '' ||
    Buffer.byteLength(name) > 200 ||
    name === '.' ||
    name === '..' ||
    /[/\\:\u0000-\u001f\u007f-\u009f]/.test(name)
  );
}

export function createWorkbenchPlatform(deps: WorkbenchDeps): WorkbenchPlatform {
  const key = randomKey();
  const grants = new Map<string, Grant>();
  const cancelled = new Map<string, number>();
  let busy = false;
  const read = deps.readFile ?? readSnapshot;

  const sweep = (): void => {
    const epoch = deps.epoch();
    const active = deps.sessionCurrent(epoch);
    for (const [handle, grant] of grants) {
      if (!active || grant.epoch !== epoch || Date.now() - grant.created >= GRANT_TTL_MS) grants.delete(handle);
    }
  };
  // Sign-out/account switch drops grants at once; TTL expiry is swept once a minute.
  const offSession = deps.onSessionChange(sweep);
  const timer = setInterval(sweep, deps.sweepMs ?? 60_000);
  timer.unref();

  const current = (epoch: number): void => {
    if (!deps.sessionCurrent(epoch)) throw new WorkbenchError('session_changed');
  };

  async function operate(epoch: number, input: WorkbenchInput): Promise<unknown> {
    current(epoch);
    if (input.op === 'logout') {
      deps.logout().catch(() => {});
      return { cleared: true };
    }
    for (const [id, stamp] of cancelled) if (Date.now() - stamp >= CANCEL_TTL_MS) cancelled.delete(id);
    if (input.op === 'cancel') {
      if (!/^[0-9a-fA-F]{32}$/.test(input.requestId)) throw new WorkbenchError('invalid_params');
      if (cancelled.size >= 128) throw new WorkbenchError('resource_limit');
      cancelled.set(input.requestId, Date.now());
      return null;
    }
    const started = Date.now();
    const check = (): void => {
      if (Date.now() - started > OP_BUDGET_MS) throw new WorkbenchError('bridge_timeout');
      current(epoch);
      if (cancelled.has(input.requestId)) throw new WorkbenchError('cancelled');
    };
    check();
    for (const [handle, grant] of grants) {
      if (grant.epoch !== epoch || Date.now() - grant.created >= GRANT_TTL_MS) grants.delete(handle);
    }
    if (input.op === 'releaseFile') {
      grants.delete(input.handle);
      return null;
    }
    if (input.op === 'readFile') {
      const grant = grants.get(input.handle);
      if (!grant) throw new WorkbenchError('permission_denied');
      check();
      // Encoded per read (a picked file is read once): the grant keeps only the bytes.
      return { content: grant.bytes.toString('base64') };
    }
    if (busy) throw new WorkbenchError('concurrency_limit');
    busy = true;
    try {
      return await exclusive(input, epoch, check);
    } finally {
      busy = false;
    }
  }

  async function exclusive(input: WorkbenchInput, epoch: number, check: () => void): Promise<unknown> {
    switch (input.op) {
      case 'openExternal': {
        let url: URL;
        try {
          url = new URL(input.url);
        } catch {
          throw new WorkbenchError('invalid_url');
        }
        if (!['https:', 'http:'].includes(url.protocol) || url.username !== '' || url.password !== '' || url.href.length > 4096) {
          throw new WorkbenchError('invalid_url');
        }
        let approved: boolean;
        try {
          approved = await deps.shell.confirm(proxyStrings.workbenchOpenExternalTitle, url.href, 'OK', 'Cancel');
        } catch {
          throw new WorkbenchError('bridge_error');
        }
        check();
        if (!approved) throw new WorkbenchError('cancelled');
        try {
          await deps.shell.openExternal(url.href);
        } catch {
          throw new WorkbenchError('bridge_error');
        }
        return null;
      }
      case 'pickFile': {
        if (grants.size >= 64) throw new WorkbenchError('resource_limit');
        let selected: string[] | null;
        try {
          selected = await deps.shell.openFileDialog({ title: proxyStrings.workbenchPickFileTitle });
        } catch {
          throw new WorkbenchError('bridge_error');
        }
        check();
        const file = selected?.[0];
        if (!file) return null;
        const name = path.basename(file);
        if (name === '') throw new WorkbenchError('invalid_params');
        const bytes = await read(file);
        check();
        let total = bytes.length;
        for (const grant of grants.values()) total += grant.bytes.length;
        if (total > 32 * 1024 * 1024) throw new WorkbenchError('resource_limit');
        const handle = randomKey();
        grants.set(handle, { epoch, created: Date.now(), bytes });
        return { handle, name, size: bytes.length };
      }
      case 'saveFile': {
        if (!validFileName(input.name)) throw new WorkbenchError('invalid_params');
        if (input.content.length > Math.floor((WORKBENCH_FILE_MAX_BYTES + 2) / 3) * 4) throw new WorkbenchError('file_too_large');
        const bytes = decodeBase64(input.content);
        if (!bytes) throw new WorkbenchError('invalid_params');
        if (bytes.length > WORKBENCH_FILE_MAX_BYTES) throw new WorkbenchError('file_too_large');
        let destination: string | null;
        try {
          destination = await deps.shell.saveFileDialog({ title: proxyStrings.workbenchSaveFileTitle, defaultPath: input.name });
        } catch {
          throw new WorkbenchError('bridge_error');
        }
        check();
        if (!destination) return null;
        await writeAtomically(destination, bytes, check);
        return { saved: true };
      }
      default:
        throw new WorkbenchError('unknown_method');
    }
  }

  async function handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    if (!permitted(req.headers, deps.port(), key)) {
      req.resume();
      return sendJson(res, 403, { code: 'permission_denied' });
    }
    // Failures answer `{code}` like the operations: the SPA reads nothing else.
    const chunks: Buffer[] = [];
    let size = 0;
    for await (const chunk of req as AsyncIterable<Buffer>) {
      size += chunk.length;
      if (size > BODY_LIMIT) return sendJson(res, 413, { code: 'file_too_large' }, NO_STORE);
      chunks.push(chunk);
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    } catch {
      return sendJson(res, 400, { code: 'invalid_params' }, NO_STORE);
    }
    const input = parseInput(parsed);
    if (!input) return sendJson(res, 422, { code: 'invalid_params' }, NO_STORE);
    const epoch = deps.epoch();
    try {
      const value = await operate(epoch, input);
      sendJson(res, 200, value ?? null, NO_STORE);
    } catch (error) {
      const code = error instanceof WorkbenchError ? error.code : 'bridge_error';
      sendJson(res, 400, { code }, NO_STORE);
    }
  }

  return {
    key,
    handle,
    operate,
    close(): void {
      offSession();
      clearInterval(timer);
      grants.clear();
      cancelled.clear();
    },
  };
}

// SPA serving: the injected index for `/`, `/index.html` and every
// miss; static files from the frontend dist (GET/HEAD, byte ranges).
import { createReadStream, readFileSync } from 'node:fs';
import { stat } from 'node:fs/promises';
import type { IncomingMessage, ServerResponse } from 'node:http';
import path from 'node:path';
import { injectAfterBody } from './chrome.ts';

/** Content types (unchanged from 1.0.x) for the file types a frontend dist and its viewers ship. */
export const MIME: Readonly<Record<string, string>> = {
  '.aac': 'audio/aac',
  '.avif': 'image/avif',
  '.bcmap': 'application/octet-stream',
  '.bmp': 'image/bmp',
  '.css': 'text/css',
  '.csv': 'text/csv',
  '.eot': 'application/vnd.ms-fontobject',
  '.gif': 'image/gif',
  '.htm': 'text/html',
  '.html': 'text/html',
  '.ico': 'image/x-icon',
  '.jpeg': 'image/jpeg',
  '.jpg': 'image/jpeg',
  '.js': 'text/javascript',
  '.json': 'application/json',
  '.map': 'application/json',
  '.md': 'text/markdown',
  '.mjs': 'text/javascript',
  '.mp3': 'audio/mpeg',
  '.mp4': 'video/mp4',
  '.oga': 'audio/ogg',
  '.ogg': 'audio/ogg',
  '.otf': 'font/otf',
  '.pdf': 'application/pdf',
  '.pfb': 'application/x-font-type1',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ttf': 'font/ttf',
  '.txt': 'text/plain',
  '.wasm': 'application/wasm',
  '.wav': 'audio/wav',
  '.webm': 'video/webm',
  '.webmanifest': 'application/manifest+json',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.xml': 'text/xml',
  '.zip': 'application/zip',
};

export const HTML_TYPE = 'text/html; charset=utf-8';

export function mimeFor(file: string): string {
  return MIME[path.extname(file).toLowerCase()] ?? 'application/octet-stream';
}

export interface BootValues {
  provisionMode: string;
  activeLocal: boolean;
  serverBase: string;
  localBase: string;
  workbenchKey: string;
}

/**
 * `window.__HG_DESKTOP__` / `__HG_PLATFORM__`. Earlier releases wrote object keys sorted,
 * so the keys are written in that order to stay byte-identical with them.
 */
export function bootScript(values: BootValues): string {
  const desktop = JSON.stringify({
    active_local: values.activeLocal,
    events_socket: true,
    local_base: values.localBase,
    provision_mode: values.provisionMode,
    server_base: values.serverBase,
  }).replaceAll('<', '\\u003c');
  const platform = JSON.stringify({ key: values.workbenchKey, platform: 'electron' });
  return `<script>window.__HG_DESKTOP__=${desktop};if(window.top===window.self)window.__HG_PLATFORM__=${platform};</script>`;
}

export function injectedIndex(webDir: string, boot: string, spaChrome: string): Buffer {
  let raw = '';
  try {
    raw = readFileSync(path.join(webDir, 'index.html'), 'utf8');
  } catch {
    // A missing dist still serves the boot block.
  }
  return Buffer.from(injectAfterBody(raw, `${boot}${spaChrome}`));
}

function methodNotAllowed(res: ServerResponse): void {
  res.writeHead(405, { allow: 'GET,HEAD', 'content-length': 0 });
  res.end();
}

/** ServeFile for the in-memory injected document. */
export function sendIndex(req: IncomingMessage, res: ServerResponse, index: Buffer): void {
  if (req.method !== 'GET' && req.method !== 'HEAD') return methodNotAllowed(res);
  res.writeHead(200, { 'content-type': HTML_TYPE, 'content-length': index.length, 'accept-ranges': 'bytes' });
  res.end(req.method === 'HEAD' ? undefined : index);
}

/** Resolve a request path inside webDir; null for traversal or undecodable paths. */
export function safeWebPath(webDir: string, pathname: string): string | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  if (decoded.includes('\0')) return null;
  const segments = decoded.split(/[\\/]/).filter((segment) => segment !== '' && segment !== '.');
  if (segments.some((segment) => segment === '..' || /^[A-Za-z]:/.test(segment))) return null;
  return path.join(webDir, ...segments);
}

async function fileInfo(file: string): Promise<{ size: number; mtime: Date } | null> {
  try {
    const info = await stat(file);
    return info.isFile() ? { size: info.size, mtime: info.mtime } : null;
  } catch {
    return null;
  }
}

/** Static file serving with the injected index as fallback. */
export async function serveStatic(
  req: IncomingMessage,
  res: ServerResponse,
  webDir: string,
  pathname: string,
  index: Buffer,
): Promise<void> {
  if (req.method !== 'GET' && req.method !== 'HEAD') return methodNotAllowed(res);
  let file = safeWebPath(webDir, pathname);
  let info = file ? await fileInfo(file) : null;
  if (file && !info && pathname.endsWith('/')) {
    file = path.join(file, 'index.html');
    info = await fileInfo(file);
  }
  if (!file || !info || path.resolve(file) === path.resolve(webDir, 'index.html')) return sendIndex(req, res, index);
  const lastModified = info.mtime.toUTCString();
  const since = req.headers['if-modified-since'];
  if (since !== undefined && Date.parse(since) >= Math.floor(info.mtime.getTime() / 1000) * 1000) {
    res.writeHead(304, { 'last-modified': lastModified });
    res.end();
    return;
  }
  const headers: Record<string, string | number> = {
    'content-type': mimeFor(file),
    'accept-ranges': 'bytes',
    'last-modified': lastModified,
  };
  let start = 0;
  let end = info.size - 1;
  let status = 200;
  const range = /^bytes=(\d*)-(\d*)$/.exec(String(req.headers.range ?? ''));
  if (range && (range[1] !== '' || range[2] !== '')) {
    if (range[1] === '') start = Math.max(0, info.size - Number(range[2]));
    else {
      start = Number(range[1]);
      if (range[2] !== '') end = Math.min(end, Number(range[2]));
    }
    if (start > end || start >= info.size) {
      res.writeHead(416, { 'content-range': `bytes */${info.size}`, 'content-length': 0 });
      res.end();
      return;
    }
    status = 206;
    headers['content-range'] = `bytes ${start}-${end}/${info.size}`;
  }
  headers['content-length'] = info.size === 0 ? 0 : end - start + 1;
  res.writeHead(status, headers);
  if (req.method === 'HEAD' || info.size === 0) {
    res.end();
    return;
  }
  const stream = createReadStream(file, { start, end });
  stream.on('error', () => res.destroy());
  res.on('close', () => stream.destroy());
  stream.pipe(res);
}

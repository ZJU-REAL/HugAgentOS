// Slim update packages carry no Python runtime: when the dependency fingerprint changes,
// download it before the old service stops. The expected sha256 comes from the signed
// package's runtime-manifest.json, so the release source only locates the file.
// Resumes partial downloads and tries the sources in order. The archive is hashed while it
// streams in, so the installer does not read the whole file a second time.
import { createHash, type Hash } from 'node:crypto';
import { createReadStream, createWriteStream } from 'node:fs';
import { mkdir, rm } from 'node:fs/promises';
import http from 'node:http';
import https from 'node:https';
import path from 'node:path';
import { Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { formatStatus } from '../net/index.ts';
import { fileSha256, fileSize, type RuntimeDownload, type VerifiedArchive } from '../payload/index.ts';
import { availableSpace, gb } from '../payload/validation.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { attemptAsync, errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';

const SPACE_MARGIN = 256 * 1024 * 1024;
const CONNECT_TIMEOUT_MS = 15_000;
/** Only a stalled transfer fails; an 800 MB runtime may legitimately take long. */
const READ_TIMEOUT_MS = 60_000;

/** Unique non-empty http(s) base URLs, in order. */
export function runtimeSources(candidates: Iterable<string>): string[] {
  const sources: string[] = [];
  for (const candidate of candidates) {
    const base = trimTrailingSlashes(candidate.trim());
    if ((base.startsWith('http://') || base.startsWith('https://')) && !sources.includes(base)) sources.push(base);
  }
  return sources;
}

export function runtimeUrl(base: string, name: string): string {
  return `${base}/api/v1/desktop/download/${name}`;
}

async function checkSpace(download: RuntimeDownload): Promise<void> {
  const parent = path.dirname(download.destination);
  await attemptAsync(S.createRuntimeDirFailed, () => mkdir(parent, { recursive: true }));
  const partial = await fileSize(download.destination);
  const required = Math.max(0, download.archiveSize - partial) + download.unpackedSize + SPACE_MARGIN;
  const available = await availableSpace(parent);
  if (available < required) throw new Error(S.downloadSpaceShort(gb(required), gb(available)));
}

function get(url: string, headers: Record<string, string>): Promise<http.IncomingMessage> {
  const transport = url.startsWith('https:') ? https : http;
  return new Promise((resolve, reject) => {
    const request = transport.get(url, { headers }, resolve);
    const connect = setTimeout(() => request.destroy(new Error('connect timeout')), CONNECT_TIMEOUT_MS);
    request.on('response', () => clearTimeout(connect));
    request.on('error', (error) => {
      clearTimeout(connect);
      reject(error);
    });
  });
}

/** 'done' carries the digest of the whole file when every byte went through this process. */
type Attempt = { kind: 'done'; sha256: string | null } | { kind: 'missing' };

/** sha256 state over the first `bytes` of a partial download; null when it cannot be read. */
async function hashPrefix(file: string, bytes: number): Promise<Hash | null> {
  const hash = createHash('sha256');
  if (bytes === 0) return hash;
  try {
    for await (const chunk of createReadStream(file, { start: 0, end: bytes - 1, highWaterMark: 1024 * 1024 })) hash.update(chunk as Buffer);
  } catch {
    return null;
  }
  return hash;
}

async function fetchFrom(
  url: string, download: RuntimeDownload, progress: (received: number, total: number) => void, isCancelled: () => boolean,
): Promise<Attempt> {
  let offset = await fileSize(download.destination);
  if (offset > download.archiveSize) {
    await rm(download.destination, { force: true });
    offset = 0;
  }
  let response: http.IncomingMessage;
  try {
    response = await get(url, offset > 0 ? { range: `bytes=${offset}-` } : {});
  } catch (error) {
    throw new Error(S.connectFailed(url, errorText(error)));
  }
  const status = response.statusCode ?? 0;
  if (status === 404) {
    response.resume();
    return { kind: 'missing' };
  }
  // 416: the partial file is already complete (or stale); verification decides.
  if (status === 416) {
    response.resume();
    return { kind: 'done', sha256: null };
  }
  if (status < 200 || status >= 300) {
    response.resume();
    throw new Error(S.downloadHttpStatus(url, formatStatus(status)));
  }
  const resume = status === 206;
  if (!resume) offset = 0;
  // Only a resumed transfer reads the partial file; the response waits paused meanwhile.
  const hash = resume ? await hashPrefix(download.destination, offset) : createHash('sha256');
  let received = offset;
  progress(received, download.archiveSize);
  response.setTimeout(READ_TIMEOUT_MS, () => response.destroy(new Error('read timeout')));
  const meter = new Transform({
    transform(chunk: Buffer, _encoding, callback) {
      if (isCancelled()) {
        callback(new Error(S.downloadCancelled));
        return;
      }
      received += chunk.length;
      hash?.update(chunk);
      progress(received, download.archiveSize);
      callback(null, chunk);
    },
  });
  try {
    await pipeline(response, meter, createWriteStream(download.destination, { flags: resume ? 'a' : 'w' }));
  } catch (error) {
    const failure = error as NodeJS.ErrnoException & { path?: string };
    if (failure.message === S.downloadCancelled) throw error;
    // The file side failed (open/write on the destination), not the transfer.
    if (failure.path === download.destination) throw new Error(`${S.writeDownloadFailed}${failure.message}`);
    throw new Error(`${S.downloadInterrupted}${failure.message}`);
  }
  return { kind: 'done', sha256: hash ? hash.digest('hex') : null };
}

/** Compare against the signed manifest; hashes the file only when no streamed digest exists. */
async function verify(file: string, expected: string, streamed: string | null): Promise<string> {
  const actual = streamed ?? (await fileSha256(file));
  if (actual.toLowerCase() !== expected.toLowerCase()) {
    await rm(file, { force: true });
    throw new Error(S.downloadHashMismatch);
  }
  return actual;
}

/**
 * Download into `download.destination`, resuming a partial file, and verify its sha256.
 * The returned digest lets installPayloads skip hashing this exact file again.
 */
export async function fetchRuntime(
  sources: string[], download: RuntimeDownload,
  progress: (received: number, total: number) => void, isCancelled: () => boolean,
): Promise<VerifiedArchive> {
  if (sources.length === 0) throw new Error(S.noDownloadSource);
  await checkSpace(download);
  const errors: string[] = [];
  for (const base of sources) {
    const url = runtimeUrl(base, download.name);
    let attempt: Attempt;
    try {
      attempt = await fetchFrom(url, download, progress, isCancelled);
    } catch (error) {
      if (isCancelled()) throw error;
      errors.push(errorText(error));
      continue;
    }
    if (attempt.kind === 'missing') {
      errors.push(S.sourceLacksRuntime(base));
      continue;
    }
    const sha256 = await verify(download.destination, download.sha256, attempt.sha256);
    return { file: download.destination, sha256 };
  }
  throw new Error(S.downloadFailed(errors.join(S.errorListSeparator)));
}

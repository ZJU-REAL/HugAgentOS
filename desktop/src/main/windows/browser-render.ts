// Render pages (skill scripts): every load goes back to the relay in the command's sandbox, and
// Page.printToPDF, which Electron's debugger lacks, is answered with webContents.printToPDF.
import type { Session, WebContents } from 'electron';
import { randomUUID } from 'node:crypto';
import type { CdpParams, RelayFetch } from '../browser-host/index.ts';

const relays = new WeakMap<Session, RelayFetch>();
const routed = new WeakSet<Session>();
// Nothing listens here: a load the handlers below miss fails instead of reaching the network.
// Without <-loopback>, Chromium would still connect to this computer's own services directly.
const DEAD_PROXY = { proxyRules: 'http://127.0.0.1:9', proxyBypassRules: '<-loopback>' };
const STREAM_CHUNK = 1024 * 1024;

async function relayed(ses: Session, request: Request): Promise<Response> {
  const relay = relays.get(ses);
  if (!relay) return Response.error();
  try {
    const body = request.body ? Buffer.from(await request.arrayBuffer()).toString('base64') : undefined;
    const headers: Record<string, string> = {};
    request.headers.forEach((value, name) => { headers[name] = value; });
    const reply = await relay({ url: request.url, method: request.method, headers, body });
    const status = reply.status >= 200 && reply.status <= 599 ? reply.status : 502;
    const empty = status === 204 || status === 304 || request.method === 'HEAD';
    const responseHeaders = new Headers(reply.headers);
    // A media element reads a file: URL in parts only when it knows their size.
    if (!empty) responseHeaders.set('content-length', String(reply.body.length));
    return new Response(empty ? null : new Uint8Array(reply.body), { status, headers: responseHeaders });
  } catch {
    return Response.error();
  }
}

/** Points a render partition at this context's relay; the handlers are installed once per partition. */
export async function routeThroughRelay(ses: Session, relay: RelayFetch): Promise<void> {
  relays.set(ses, relay);
  if (routed.has(ses)) return;
  routed.add(ses);
  for (const scheme of ['file', 'http', 'https']) ses.protocol.handle(scheme, (request) => relayed(ses, request));
  ses.webRequest.onBeforeRequest({ urls: ['ws://*/*', 'wss://*/*'] }, (_details, callback) => callback({ cancel: true }));
  await ses.setProxy(DEAD_PROXY);
}

export function releaseRelay(ses: Session): void {
  relays.delete(ses);
}

const inches = (value: unknown): number | undefined => (typeof value === 'number' && value >= 0 ? value : undefined);

/** Page.printToPDF with Chrome's parameters; ReturnAsStream results are read back through IO.read. */
export async function printToPDF(wc: WebContents, params: CdpParams, streams: Map<string, Buffer>): Promise<CdpParams> {
  const width = inches(params.paperWidth) ?? 8.5;
  const height = inches(params.paperHeight) ?? 11;
  const pdf = await wc.printToPDF({
    landscape: Boolean(params.landscape),
    displayHeaderFooter: Boolean(params.displayHeaderFooter),
    printBackground: Boolean(params.printBackground),
    scale: typeof params.scale === 'number' ? params.scale : 1,
    pageSize: { width, height },
    margins: {
      top: inches(params.marginTop) ?? 0.4,
      bottom: inches(params.marginBottom) ?? 0.4,
      left: inches(params.marginLeft) ?? 0.4,
      right: inches(params.marginRight) ?? 0.4,
    },
    pageRanges: typeof params.pageRanges === 'string' ? params.pageRanges : '',
    headerTemplate: typeof params.headerTemplate === 'string' ? params.headerTemplate : '',
    footerTemplate: typeof params.footerTemplate === 'string' ? params.footerTemplate : '',
    preferCSSPageSize: Boolean(params.preferCSSPageSize),
    generateTaggedPDF: Boolean(params.generateTaggedPDF),
    generateDocumentOutline: Boolean(params.generateDocumentOutline),
  });
  if (params.transferMode !== 'ReturnAsStream') return { data: pdf.toString('base64') };
  const handle = `pdf-${randomUUID()}`;
  streams.set(handle, pdf);
  return { data: '', stream: handle };
}

export function readStream(streams: Map<string, Buffer>, method: string, params: CdpParams): CdpParams | null {
  const handle = typeof params.handle === 'string' ? params.handle : '';
  const data = streams.get(handle);
  if (!data) return null;
  if (method === 'IO.close') {
    streams.delete(handle);
    return {};
  }
  const size = typeof params.size === 'number' && params.size > 0 ? Math.min(params.size, STREAM_CHUNK) : STREAM_CHUNK;
  const chunk = data.subarray(0, size);
  streams.set(handle, data.subarray(chunk.length));
  return { base64Encoded: true, data: chunk.toString('base64'), eof: chunk.length === data.length };
}

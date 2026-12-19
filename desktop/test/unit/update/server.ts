// Test package server for staging tests: Ranged / IgnoreRange / Busy behaviours.
import { serveHttp } from '../_helpers.ts';

export type Serve = { kind: 'ranged' | 'ignore-range'; body: Buffer } | { kind: 'busy' };

export interface PackageServer {
  url: string;
  /** [range, update mode] headers of every request. */
  seen: [string | null, string | null][];
  close(): Promise<void>;
}

export async function serve(behaviour: Serve): Promise<PackageServer> {
  const seen: [string | null, string | null][] = [];
  const { base, close } = await serveHttp((req, res) => {
    const range = req.headers.range ?? null;
    const mode = (req.headers['x-desktop-update-mode'] as string | undefined) ?? null;
    seen.push([range, mode]);
    if (behaviour.kind === 'busy') return res.writeHead(503).end();
    const body = behaviour.body;
    const start = range ? Number(/^bytes=(\d+)-$/.exec(range)?.[1]) : null;
    if (behaviour.kind === 'ranged' && start !== null) {
      if (start >= body.length) return res.writeHead(416).end();
      res.writeHead(206, { 'content-range': `bytes ${start}-${body.length - 1}/${body.length}`, 'content-length': body.length - start });
      return res.end(body.subarray(start));
    }
    res.writeHead(200, { 'content-length': body.length });
    res.end(body);
  });
  return { url: `${base}/pkg`, seen, close };
}

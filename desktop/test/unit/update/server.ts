// Test package server for downloads; `/missing/...` is 404.
import type { TestContext } from 'node:test';
import { serveHttp } from '../_helpers.ts';

export interface PackageServer {
  base: string;
  url: string;
  /** Range header of every package request. */
  seen: (string | null)[];
}

export async function serve(t: TestContext, behaviour: { kind: 'ranged' | 'ignore-range'; body: Buffer }): Promise<PackageServer> {
  const seen: (string | null)[] = [];
  const { base } = await serveHttp((req, res) => {
    if (req.url?.startsWith('/missing/')) return res.writeHead(404, { 'content-length': 0 }).end();
    const range = req.headers.range ?? null;
    seen.push(range);
    const body = behaviour.body;
    const start = range ? Number(/^bytes=(\d+)-$/.exec(range)?.[1]) : null;
    if (behaviour.kind === 'ranged' && start !== null) {
      if (start >= body.length) return res.writeHead(416, { 'content-length': 0, 'content-range': `bytes */${body.length}` }).end();
      res.writeHead(206, { 'content-range': `bytes ${start}-${body.length - 1}/${body.length}`, 'content-length': body.length - start });
      return res.end(body.subarray(start));
    }
    res.writeHead(200, { 'content-length': body.length });
    res.end(body);
  }, t);
  return { base, url: `${base}/pkg`, seen };
}

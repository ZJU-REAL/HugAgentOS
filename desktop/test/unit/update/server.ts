// Test package server for staging tests: Ranged / IgnoreRange / Busy behaviours.
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';

export type Serve = { kind: 'ranged' | 'ignore-range'; body: Buffer } | { kind: 'busy' };

export interface PackageServer {
  url: string;
  /** [range, update mode] headers of every request. */
  seen: [string | null, string | null][];
  close(): Promise<void>;
}

export async function serve(behaviour: Serve): Promise<PackageServer> {
  const seen: [string | null, string | null][] = [];
  const server = createServer((req, res) => {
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
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}/pkg`,
    seen,
    close: () => new Promise((resolve) => { server.closeAllConnections(); server.close(() => resolve()); }),
  };
}

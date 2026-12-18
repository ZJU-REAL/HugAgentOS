// Same-origin and routing predicates.
import type { IncomingHttpHeaders } from 'node:http';

function header(headers: IncomingHttpHeaders, name: string): string | undefined {
  const value = headers[name];
  return Array.isArray(value) ? value[0] : value;
}

/** The listener's origin: windows only ever load http://127.0.0.1:<port>. */
export function ownOrigin(port: number): string {
  return `http://127.0.0.1:${port}`;
}

/**
 * Whether the request comes from this window's own page. The proxy injects credentials on
 * behalf of the caller, so only pages on its own origin may use it. Without `Origin`,
 * `Sec-Fetch-Site` must say same-origin or none.
 */
export function isSameOrigin(headers: IncomingHttpHeaders, port: number): boolean {
  const origin = header(headers, 'origin');
  if (origin !== undefined) return origin === ownOrigin(port);
  const site = header(headers, 'sec-fetch-site');
  if (site === undefined) return false;
  const lower = site.toLowerCase();
  return lower === 'same-origin' || lower === 'none';
}

/**
 * Whether the request names this listener. A site whose DNS name was re-pointed at 127.0.0.1
 * reaches the port under its own name and would read the page with its native key.
 */
export function isOwnHost(headers: IncomingHttpHeaders, port: number): boolean {
  return headers.host === `127.0.0.1:${port}`;
}

const ASSET_ID = /^[A-Za-z0-9_-]{43}$/;

/** Opaque, capability-scoped module assets may be read cross-origin (GET/HEAD only). */
export function isModuleAssetRequest(method: string, path: string): boolean {
  if (method !== 'GET' && method !== 'HEAD') return false;
  // An encoded separator could leave the asset prefix once a server further on decodes it.
  if (/%2f|%5c/i.test(path)) return false;
  const parts = path.replace(/^\/+/, '').split('/');
  return (
    parts.length >= 6 &&
    parts[0] === 'api' &&
    parts[1] === 'v1' &&
    parts[2] === 'plugin-resource-assets' &&
    (parts[3] === 'local' || parts[3] === 'cloud') &&
    ASSET_ID.test(parts[4] ?? '')
  );
}

/** Sites and their management APIs only live in the cloud. */
export function isCloudSitePath(path: string): boolean {
  return (
    path === '/site' ||
    path.startsWith('/site/') ||
    path === '/api/v1/sites' ||
    path.startsWith('/api/v1/sites/') ||
    path === '/api/v1/applications' ||
    path.startsWith('/api/v1/applications/') ||
    path === '/applications-mcp' ||
    path.startsWith('/applications-mcp/')
  );
}

/** Paths forwarded to the backend. */
export function isProxyPath(path: string): boolean {
  for (const prefix of ['/api', '/files', '/site', '/applications-mcp']) {
    if (path === prefix || path.startsWith(`${prefix}/`)) return true;
  }
  return path.startsWith('/docs/');
}

/** `hg_target=local` appears as an exact query pair. */
export function queryTargetsLocal(query: string): boolean {
  return query.split('&').some((pair) => pair === 'hg_target=local');
}

// Session tokens live in the OS credential store under a per-config, per-server account key;
// the `auth-cleared` tombstone stops a resurrected account.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import type { CredentialStore, TokenStore } from '../contracts/index.ts';
import { CLOUD_REQUEST_TIMEOUT_MS } from '../constants.ts';
import { type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import { sessionCookie } from './cookie.ts';

const TOMBSTONE = 'auth-cleared';

/**
 * Canonical config dir, the hash input of every stored credential key: changing one byte logs
 * every user out. On Windows it is the verbatim form (`\\?\C:\…`, `\\?\UNC\server\share\…`),
 * which Node's realpath strips, so add it back.
 */
export function canonicalConfigDir(configDir: string): string {
  let resolved: string;
  try {
    resolved = fs.realpathSync.native(configDir);
  } catch {
    return configDir; // canonicalize() failed → hash the path as given.
  }
  return verbatimPath(resolved);
}

/** Windows drive / UNC paths rewritten to the verbatim `\\?\` form; others unchanged. */
export function verbatimPath(resolved: string): string {
  if (/^[A-Za-z]:\\/.test(resolved)) return `\\\\?\\${resolved}`;
  if (resolved.startsWith('\\\\') && !resolved.startsWith('\\\\?\\')) return `\\\\?\\UNC\\${resolved.slice(2)}`;
  return resolved;
}

/** Credential account key: `<prefix>/session/<sha256(canonical(config_dir) \0 base)>`. */
export function accountKey(configDir: string, serverBase: string, prefix: string): string {
  const hash = crypto.createHash('sha256');
  hash.update(Buffer.from(canonicalConfigDir(configDir), 'utf8'));
  hash.update(Buffer.from([0]));
  hash.update(Buffer.from(trimTrailingSlashes(serverBase), 'utf8'));
  return `${prefix}/session/${hash.digest('hex')}`;
}

/** Load the token: nothing after a logout (tombstone), otherwise what the credential store holds. */
export function loadToken(
  configDir: string, serverBase: string, store: CredentialStore, prefix: string,
): string | null {
  if (fs.existsSync(path.join(configDir, TOMBSTONE))) return null;
  try {
    return store.read(accountKey(configDir, serverBase, prefix)) || null;
  } catch (error) {
    console.error(sessionStrings.credentialStoreUnavailable(errorText(error)));
    return null;
  }
}

/** Save or clear (`token === null`) the token. */
export function saveToken(
  configDir: string, serverBase: string, token: string | null, store: CredentialStore, prefix: string,
): void {
  const key = accountKey(configDir, serverBase, prefix);
  // A non-secret tombstone stops an unavailable credential service from resurrecting
  // an older account after logout or failed persistence.
  try {
    fs.mkdirSync(configDir, { recursive: true });
  } catch {
    // best effort: the credential write below decides the outcome
  }
  const marker = path.join(configDir, TOMBSTONE);
  try {
    fs.writeFileSync(marker, '');
  } catch {
    // best effort
  }
  let persisted = false;
  try {
    if (token !== null) store.write(key, token);
    else store.delete(key);
    persisted = true;
  } catch (error) {
    console.error(sessionStrings.credentialSaveFailed(errorText(error)));
  }
  if (persisted && token !== null) {
    try {
      fs.rmSync(marker, { force: true });
    } catch {
      // best effort
    }
  }
}

/** `prefix` is the brand's credential prefix (`Brand.credentialPrefix`); it is part of every stored key. */
export function createTokenStore(
  paths: { configDir: string }, credentials: CredentialStore, prefix: string,
): TokenStore {
  return {
    load: (serverBase) => loadToken(paths.configDir, serverBase, credentials, prefix),
    save: (serverBase, token) => saveToken(paths.configDir, serverBase, token, credentials, prefix),
    clear: (serverBase) => saveToken(paths.configDir, serverBase, null, credentials, prefix),
  };
}

export type SessionVerdict = 'valid' | 'rejected';

/**
 * One `session/check` round trip against the trimmed `serverBase`. `undefined` when the server could not
 * answer (timeout, connection error, 5xx): callers keep the token and may retry.
 */
export async function checkSession(
  http: HttpClient,
  serverBase: string,
  cookieName: string,
  token: string,
): Promise<SessionVerdict | undefined> {
  try {
    const response = await http.request(`${serverBase}/api/v1/auth/session/check`, {
      headers: { cookie: sessionCookie(cookieName, token) },
      timeoutMs: CLOUD_REQUEST_TIMEOUT_MS,
    });
    if (response.ok) return 'valid';
    if (response.status === 401 || response.status === 403) return 'rejected';
    return undefined;
  } catch {
    return undefined;
  }
}

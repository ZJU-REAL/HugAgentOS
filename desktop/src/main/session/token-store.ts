// Session tokens live in the OS credential store under a per-config, per-server account key,
// auth.json is migration-only, and the `auth-cleared` tombstone stops a resurrected account.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import type { CredentialStore, TokenStore } from '../contracts/index.ts';
import { CLOUD_REQUEST_TIMEOUT_MS, type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';

const LEGACY_FILE = 'auth.json';
export const TOMBSTONE = 'auth-cleared';

/**
 * Canonical config dir as earlier releases hashed it. On Windows that was the verbatim form
 * (`\\?\C:\…`, `\\?\UNC\server\share\…`) while Node's realpath strips it, so add it back:
 * the hash input must stay byte-identical to earlier releases or every user is logged out.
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

/** Credential account key: `HugAgentOS/session/<sha256(canonical(config_dir) \0 base)>`. */
export function accountKey(configDir: string, serverBase: string): string {
  const hash = crypto.createHash('sha256');
  hash.update(Buffer.from(canonicalConfigDir(configDir), 'utf8'));
  hash.update(Buffer.from([0]));
  hash.update(Buffer.from(trimTrailingSlashes(serverBase), 'utf8'));
  return `HugAgentOS/session/${hash.digest('hex')}`;
}

function removeLegacy(configDir: string): void {
  try {
    fs.unlinkSync(path.join(configDir, LEGACY_FILE));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') console.error(sessionStrings.legacyAuthRemoveFailed(errorText(error)));
  }
}

function readLegacyToken(configDir: string): string | null {
  try {
    const parsed: unknown = JSON.parse(fs.readFileSync(path.join(configDir, LEGACY_FILE), 'utf8'));
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const token = (parsed as { token?: unknown }).token;
    // A non-string, non-null token fails the whole record.
    return typeof token === 'string' && token.length > 0 ? token : null;
  } catch {
    return null;
  }
}

/** Load the token: tombstone first, then the credential store, then the legacy auth.json migration. */
export function loadToken(configDir: string, serverBase: string, store: CredentialStore): string | null {
  const key = accountKey(configDir, serverBase);
  if (fs.existsSync(path.join(configDir, TOMBSTONE))) {
    removeLegacy(configDir);
    return null;
  }
  let stored: string | null = null;
  try {
    const value = store.read(key);
    stored = value ? value : null;
  } catch (error) {
    console.error(sessionStrings.credentialStoreUnavailable(errorText(error)));
  }
  const legacy = readLegacyToken(configDir);
  const token = stored ?? legacy;
  if (legacy !== null && token !== null) {
    try {
      store.write(key, token);
    } catch (error) {
      console.error(sessionStrings.credentialMigrationFailed(errorText(error)));
      try {
        fs.writeFileSync(path.join(configDir, TOMBSTONE), '');
      } catch {
        // best effort
      }
    }
  }
  // Never retain the old plaintext file, including malformed/empty legacy records.
  removeLegacy(configDir);
  return token;
}

/** Save or clear (`token === null`) the token. */
export function saveToken(configDir: string, serverBase: string, token: string | null, store: CredentialStore): void {
  const key = accountKey(configDir, serverBase);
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
  removeLegacy(configDir);
}

export function createTokenStore(paths: { configDir: string }, credentials: CredentialStore): TokenStore {
  return {
    load: (serverBase) => loadToken(paths.configDir, serverBase, credentials),
    save: (serverBase, token) => saveToken(paths.configDir, serverBase, token, credentials),
    clear: (serverBase) => saveToken(paths.configDir, serverBase, null, credentials),
  };
}

export type SessionVerdict = 'valid' | 'rejected';

/**
 * One `session/check` round trip. `undefined` when the server could not
 * answer (timeout, connection error, 5xx): callers keep the token and may retry.
 */
export async function checkSession(
  http: HttpClient,
  serverBase: string,
  cookieName: string,
  token: string,
): Promise<SessionVerdict | undefined> {
  try {
    const response = await http.request(`${trimTrailingSlashes(serverBase)}/api/v1/auth/session/check`, {
      headers: { cookie: `${cookieName}=${token}` },
      timeoutMs: CLOUD_REQUEST_TIMEOUT_MS,
    });
    if (response.ok) return 'valid';
    if (response.status === 401 || response.status === 403) return 'rejected';
    return undefined;
  } catch {
    return undefined;
  }
}

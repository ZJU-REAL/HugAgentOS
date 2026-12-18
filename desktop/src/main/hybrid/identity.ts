// Bridge secret, device id, cloud identity and capability token issue.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { cloudJson, cloudSend, phrasedErrors, type HttpClient } from '../net/index.ts';
import { sessionCookie } from '../session/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { atomicWrite } from '../util/fs.ts';

/** `<config_dir>/bridge.secret`: reuse when ≥ 32 chars after trim, else 64 fresh hex chars (0600). */
export function loadOrCreateBridgeSecret(paths: { configDir: string }): string {
  const file = path.join(paths.configDir, 'bridge.secret');
  try {
    const trimmed = fs.readFileSync(file, 'utf8').trim();
    if (trimmed.length >= 32) return trimmed;
  } catch {
    // missing or unreadable → generate
  }
  const secret = crypto.randomBytes(32).toString('hex');
  try {
    atomicWrite(file, secret, { mode: 0o600 });
  } catch (error) {
    console.error(sessionStrings.hybridSecretWriteFailed(errorText(error)));
  }
  return secret;
}

/** Stable non-secret installation identity (`<config_dir>/device-id`, 64 hex). Throws on a corrupt file. */
export function loadOrCreateDeviceId(paths: { configDir: string }): string {
  const file = path.join(paths.configDir, 'device-id');
  let existing: string | null = null;
  try {
    existing = fs.readFileSync(file, 'utf8');
  } catch {
    existing = null;
  }
  if (existing !== null) {
    const value = existing.trim();
    if (value.length === 64 && /^[0-9a-fA-F]+$/.test(value)) return value;
    throw new Error(sessionStrings.hybridDeviceIdInvalid);
  }
  const id = crypto.randomBytes(32).toString('hex');
  // Atomic: a half-written id is refused above, and then the app could never start again.
  try {
    atomicWrite(file, id);
  } catch (error) {
    throw new Error(sessionStrings.hybridDeviceIdSaveFailed(errorText(error)));
  }
  return id;
}

export async function clearCloudBridge(http: HttpClient, localBase: string, bridgeSecret: string): Promise<void> {
  await cloudSend(
    http,
    `${localBase}/api/v1/desktop/capability/cloud-bridge`,
    { method: 'DELETE', headers: { authorization: `Bearer ${bridgeSecret}` } },
    phrasedErrors(sessionStrings.hybridClearBridgeFailed, sessionStrings.hybridClearBridgeHttp),
  );
}

/** Why the cloud user could not be read: the generic failure plus the detail. */
const userFailed = (detail: string) => `${sessionStrings.hybridUserFetchFailed}: ${detail}`;
const userErrors = phrasedErrors(userFailed, (status) => userFailed(`HTTP ${status}`), userFailed);

/**
 * `host:port` of the cloud, part of stored user ids. The local backend derives the same key from
 * the capability token (features/desktop/bridge/identity.py shell_user_center_id).
 */
function cloudHostKey(cloudBase: string): string {
  let url: URL;
  try {
    url = new URL(cloudBase);
  } catch (error) {
    throw new Error(sessionStrings.hybridCloudBaseInvalid(errorText(error)));
  }
  return `${url.hostname}:${url.port || (url.protocol === 'https:' ? 443 : 80)}`;
}

/**
 * The bridge user JSON from `/api/v1/me` data. Throws without a `user_center_id`: the cloud
 * refuses capability tokens for such a session, so no other id could ever match.
 */
export function bridgeUserJson(cloudBase: string, data: Record<string, unknown>): string {
  const ucid = data.user_center_id;
  if (typeof ucid !== 'string' || ucid.trim() === '') throw new Error(userFailed('user_center_id missing'));
  const str = (value: unknown) => (typeof value === 'string' ? value : null);
  return JSON.stringify({
    avatar_url: str(data.avatar_url),
    email: str(data.email),
    // The cloud host prefix keeps identities from different clouds apart on one machine.
    user_center_id: `cloud:${cloudHostKey(cloudBase)}:${ucid}`,
    username: str(data.username) ?? ucid,
  });
}

/** `/api/v1/me` (trimmed `cloudBase`) → bridge user JSON; throws a phrased error on any failure. */
export async function fetchCloudUser(http: HttpClient, cloudBase: string, cookieName: string, token: string): Promise<string> {
  const data = await cloudJson(http, `${cloudBase}/api/v1/me`, { headers: { cookie: sessionCookie(cookieName, token) } }, userErrors);
  return bridgeUserJson(cloudBase, data);
}

/** Exchanges the cloud session (trimmed `cloudBase`) for a capability token bound to `deviceId`. */
export async function issueCapabilityOnce(
  http: HttpClient,
  cloudBase: string,
  cookieName: string,
  token: string,
  deviceId: string,
): Promise<{ token: string; expiresIn: number }> {
  const data = await cloudJson(
    http,
    `${cloudBase}/api/v1/desktop/capability/token`,
    { method: 'POST', json: { device_id: deviceId }, headers: { cookie: sessionCookie(cookieName, token) } },
    phrasedErrors(sessionStrings.hybridTokenRequestFailed, sessionStrings.hybridTokenHttp, sessionStrings.hybridTokenParseFailed),
  );
  const capability = data.token;
  if (typeof capability !== 'string' || capability === '') throw new Error(sessionStrings.hybridTokenMissing);
  const ttl = data.expires_in;
  if (typeof ttl !== 'number' || !Number.isInteger(ttl) || ttl <= 0 || ttl > 600) throw new Error(sessionStrings.hybridTokenTtlInvalid);
  if (data.device_id !== deviceId) throw new Error(sessionStrings.hybridTokenDeviceMismatch);
  if (typeof data.authorization_epoch !== 'number' || !Number.isInteger(data.authorization_epoch)) {
    throw new Error(sessionStrings.hybridTokenEpochMissing);
  }
  return { token: capability, expiresIn: ttl };
}

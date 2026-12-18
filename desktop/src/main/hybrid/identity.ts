// Bridge secret, device id, cloud identity and capability token issue.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { CLOUD_REQUEST_TIMEOUT_MS, envelopeData, formatStatus, type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { atomicWrite } from '../util/fs.ts';
import { trimTrailingSlashes } from '../util/url.ts';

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
  fs.mkdirSync(paths.configDir, { recursive: true });
  let fd: number;
  try {
    fd = fs.openSync(file, 'wx');
  } catch (error) {
    throw new Error(sessionStrings.hybridDeviceIdSaveFailed(errorText(error)));
  }
  try {
    fs.writeSync(fd, id);
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
  return id;
}

export async function clearCloudBridge(http: HttpClient, localBase: string, bridgeSecret: string): Promise<void> {
  let response;
  try {
    response = await http.request(`${localBase}/api/v1/desktop/capability/cloud-bridge`, {
      method: 'DELETE',
      headers: { authorization: `Bearer ${bridgeSecret}` },
      timeoutMs: 15_000,
    });
  } catch (error) {
    throw new Error(sessionStrings.hybridClearBridgeFailed(errorText(error)));
  }
  if (!response.ok) throw new Error(sessionStrings.hybridClearBridgeHttp(formatStatus(response.status)));
}

const DEFAULT_PORTS: Record<string, number> = { 'http:': 80, 'https:': 443, 'ws:': 80, 'wss:': 443, 'ftp:': 21 };

/** `host:port` with the scheme's default port (80 when unknown), or "cloud". */
export function cloudHostKey(cloudBase: string): string {
  try {
    const url = new URL(cloudBase);
    if (!url.hostname) return 'cloud';
    const port = url.port ? Number(url.port) : (DEFAULT_PORTS[url.protocol] ?? 80);
    return `${url.hostname}:${port}`;
  } catch {
    return 'cloud';
  }
}

/** The bridge user JSON from `/api/v1/me` data (keys sorted, unchanged from 1.0.x). */
export function bridgeUserJson(cloudBase: string, data: Record<string, unknown>): string | null {
  const center = data.user_center_id;
  const ucid =
    typeof center === 'string' && center.trim() !== ''
      ? center
      : typeof data.user_id === 'string'
        ? data.user_id
        : null;
  if (ucid === null) return null;
  const str = (value: unknown) => (typeof value === 'string' ? value : null);
  return JSON.stringify({
    avatar_url: str(data.avatar_url),
    email: str(data.email),
    // The cloud host prefix keeps identities from different clouds apart on one machine.
    user_center_id: `cloud:${cloudHostKey(cloudBase)}:${ucid}`,
    username: str(data.username) ?? ucid,
  });
}

/** `/api/v1/me` → bridge user JSON, or null on any failure. */
export async function fetchCloudUser(http: HttpClient, cloudBase: string, cookieName: string, token: string): Promise<string | null> {
  try {
    const response = await http.request(`${trimTrailingSlashes(cloudBase)}/api/v1/me`, {
      headers: { cookie: `${cookieName}=${token}` },
      timeoutMs: CLOUD_REQUEST_TIMEOUT_MS,
    });
    if (!response.ok) return null;
    const body = response.json<unknown>();
    const data = envelopeData(body) ?? body;
    if (data === null || typeof data !== 'object' || Array.isArray(data)) return null;
    return bridgeUserJson(cloudBase, data as Record<string, unknown>);
  } catch {
    return null;
  }
}

export async function issueCapabilityOnce(
  http: HttpClient,
  cloudBase: string,
  cookieName: string,
  token: string,
  deviceId: string,
): Promise<{ token: string; expiresIn: number }> {
  const base = trimTrailingSlashes(cloudBase);
  let response;
  try {
    response = await http.request(`${base}/api/v1/desktop/capability/token`, {
      method: 'POST',
      json: { device_id: deviceId },
      headers: { cookie: `${cookieName}=${token}` },
      timeoutMs: CLOUD_REQUEST_TIMEOUT_MS,
    });
  } catch (error) {
    throw new Error(sessionStrings.hybridTokenRequestFailed(errorText(error)));
  }
  if (!response.ok) throw new Error(sessionStrings.hybridTokenHttp(formatStatus(response.status)));
  let body: unknown;
  try {
    body = response.json();
  } catch (error) {
    throw new Error(sessionStrings.hybridTokenParseFailed(errorText(error)));
  }
  const data = envelopeData(body) ?? {};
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

/** Standard padded base64. */
export function base64Encode(input: Uint8Array | string): string {
  return Buffer.from(typeof input === 'string' ? Buffer.from(input, 'utf8') : input).toString('base64');
}

// Fetch the cloud model topology and import it rewritten to the
// capability gateway. Real model credentials and cloud-only addresses never reach the client.
import { CLOUD_REQUEST_TIMEOUT_MS, envelopeData, formatStatus, type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';

/** Characters percent-encoded in a URL path segment on http/https (unchanged from 1.0.x). */
const SEGMENT_RESERVED = new Set([' ', '"', '#', '<', '>', '?', '`', '{', '}', '/', '%', '\\']);

function encodeSegment(segment: string): string {
  let out = '';
  for (const byte of Buffer.from(segment, 'utf8')) {
    const ch = String.fromCharCode(byte);
    out += byte < 0x20 || byte >= 0x7f || SEGMENT_RESERVED.has(ch) ? `%${byte.toString(16).toUpperCase().padStart(2, '0')}` : ch;
  }
  return out;
}

const SINGLE_DOT = new Set(['.', '%2e']);
const DOUBLE_DOT = new Set(['..', '.%2e', '%2e.', '%2e%2e']);

/** `<cloud>/api/v1/desktop/capability/gateway/models/<provider_id>` with those segment rules. */
export function modelGatewayUrl(cloudBase: string, providerId: string): string {
  let url: URL;
  try {
    url = new URL(cloudBase);
  } catch (error) {
    throw new Error(sessionStrings.hybridCloudBaseInvalid(errorText(error)));
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error(sessionStrings.hybridCloudBaseNotBase);
  const segments = url.pathname.split('/').slice(1);
  if (segments.length > 0 && segments[segments.length - 1] === '') segments.pop(); // pop_if_empty
  for (const raw of ['api', 'v1', 'desktop', 'capability', 'gateway', 'models', providerId]) {
    const encoded = encodeSegment(raw);
    const lower = encoded.toLowerCase();
    if (SINGLE_DOT.has(lower)) continue;
    if (DOUBLE_DOT.has(lower)) {
      segments.pop();
      continue;
    }
    segments.push(encoded);
  }
  url.pathname = `/${segments.join('/')}`;
  return trimTrailingSlashes(url.toString());
}

export interface ModelImportPayload {
  providers: Record<string, unknown>[];
  role_assignments: unknown[];
  overwrite: true;
}

export function modelImportPayload(
  manifest: Record<string, unknown>,
  cloudBase: string,
  capabilityToken: string,
): { payload: ModelImportPayload; count: number } {
  const providers = manifest.providers;
  if (!Array.isArray(providers)) throw new Error(sessionStrings.hybridManifestNoProviders);
  const roleAssignments = manifest.role_assignments;
  if (!Array.isArray(roleAssignments)) throw new Error(sessionStrings.hybridManifestNoRoles);
  const rewritten = providers.map((provider: unknown) => {
    if (provider === null || typeof provider !== 'object' || Array.isArray(provider)) {
      throw new Error(sessionStrings.hybridManifestNonObject);
    }
    const object = { ...(provider as Record<string, unknown>) };
    const id = typeof object.provider_id === 'string' ? object.provider_id.trim() : '';
    if (!id) throw new Error(sessionStrings.hybridManifestEmptyProvider);
    object.base_url = modelGatewayUrl(cloudBase, id);
    object.api_key = capabilityToken;
    return object;
  });
  return { payload: { providers: rewritten, role_assignments: roleAssignments, overwrite: true }, count: rewritten.length };
}

export interface ModelTopology {
  payload: ModelImportPayload;
  count: number;
  revision: string;
}

/** Model topology plus its cloud revision; `null` means unchanged since `knownRevision` (HTTP 304). */
export async function fetchModelPayload(
  http: HttpClient,
  cloudBase: string,
  capabilityToken: string,
  deviceId: string,
  knownRevision: string | null,
): Promise<ModelTopology | null> {
  const base = trimTrailingSlashes(cloudBase);
  const headers: Record<string, string> = {
    'x-desktop-device-id': deviceId,
    authorization: `Bearer ${capabilityToken}`,
  };
  if (knownRevision !== null) headers['if-none-match'] = `"${knownRevision}"`;
  let response;
  try {
    response = await http.request(`${base}/api/v1/desktop/capability/models`, { headers, timeoutMs: CLOUD_REQUEST_TIMEOUT_MS });
  } catch (error) {
    throw new Error(sessionStrings.hybridManifestRequestFailed(errorText(error)));
  }
  if (response.status === 304) return null;
  if (!response.ok) throw new Error(sessionStrings.hybridManifestHttp(formatStatus(response.status)));
  let body: unknown;
  try {
    body = response.json();
  } catch (error) {
    throw new Error(sessionStrings.hybridManifestParseFailed(errorText(error)));
  }
  const manifest = envelopeData(body) ?? {};
  const revision = manifest.revision;
  if (typeof revision !== 'string' || revision === '') throw new Error(sessionStrings.hybridManifestNoRevision);
  const { payload, count } = modelImportPayload(manifest, base, capabilityToken);
  return { payload, count, revision };
}

export async function importModelsOnce(http: HttpClient, localBase: string, payload: ModelImportPayload, bridgeSecret: string): Promise<void> {
  let response;
  try {
    response = await http.request(`${localBase}/api/v1/models/import`, {
      method: 'POST',
      headers: { authorization: `Bearer ${bridgeSecret}` },
      json: payload,
      timeoutMs: 15_000,
    });
  } catch (error) {
    throw new Error(sessionStrings.hybridImportFailed(errorText(error)));
  }
  if (!response.ok) throw new Error(sessionStrings.hybridImportHttp(formatStatus(response.status)));
}

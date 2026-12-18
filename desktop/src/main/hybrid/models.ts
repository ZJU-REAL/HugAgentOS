// Fetch the cloud model topology and import it rewritten to the
// capability gateway. Real model credentials and cloud-only addresses never reach the client.
import { cloudSend, phrasedErrors, responseData, type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';

/** `<cloud>/api/v1/desktop/capability/gateway/models/<provider_id>`. */
function modelGatewayUrl(cloudBase: string, providerId: string): string {
  let url: URL;
  try {
    url = new URL(cloudBase);
  } catch (error) {
    throw new Error(sessionStrings.hybridCloudBaseInvalid(errorText(error)));
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error(sessionStrings.hybridCloudBaseNotBase);
  return `${trimTrailingSlashes(url.href)}/api/v1/desktop/capability/gateway/models/${encodeURIComponent(providerId)}`;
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

/** Model topology (trimmed `cloudBase`) plus its cloud revision; `null` means unchanged since `knownRevision` (HTTP 304). */
export async function fetchModelPayload(
  http: HttpClient,
  cloudBase: string,
  capabilityToken: string,
  deviceId: string,
  knownRevision: string | null,
): Promise<ModelTopology | null> {
  const headers: Record<string, string> = {
    'x-desktop-device-id': deviceId,
    authorization: `Bearer ${capabilityToken}`,
  };
  if (knownRevision !== null) headers['if-none-match'] = `"${knownRevision}"`;
  const errors = phrasedErrors(
    sessionStrings.hybridManifestRequestFailed,
    sessionStrings.hybridManifestHttp,
    sessionStrings.hybridManifestParseFailed,
  );
  const response = await cloudSend(http, `${cloudBase}/api/v1/desktop/capability/models`, { headers, allow: [304] }, errors);
  if (response.status === 304) return null;
  const manifest = responseData(response, errors);
  const revision = manifest.revision;
  if (typeof revision !== 'string' || revision === '') throw new Error(sessionStrings.hybridManifestNoRevision);
  const { payload, count } = modelImportPayload(manifest, cloudBase, capabilityToken);
  return { payload, count, revision };
}

export async function importModelsOnce(http: HttpClient, localBase: string, payload: ModelImportPayload, bridgeSecret: string): Promise<void> {
  await cloudSend(
    http,
    `${localBase}/api/v1/models/import`,
    { method: 'POST', headers: { authorization: `Bearer ${bridgeSecret}` }, json: payload },
    phrasedErrors(sessionStrings.hybridImportFailed, sessionStrings.hybridImportHttp),
  );
}

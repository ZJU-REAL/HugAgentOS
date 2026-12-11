// One capability issue → model fetch → bridge push → model import round.
import { formatStatus, type HttpClient } from '../net/index.ts';
import type { DesktopSessionState } from '../session/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import { issueCapabilityOnce } from './identity.ts';
import { fetchModelPayload, importModelsOnce } from './models.ts';

/** Immutable connection settings and one session owner travel together. */
export interface BridgeContext {
  http: HttpClient;
  cloudBase: string;
  cookieName: string;
  session: DesktopSessionState;
  bridgeSecret: string;
  deviceId: string;
  /** http://127.0.0.1:<brand port> (local_server_base). */
  localBase: string;
  /** LocalServerManager.notifyChanged. */
  notifyChanged(): void;
}

export async function pushCapabilityOnce(
  ctx: BridgeContext,
  capabilityToken: string,
  expiresIn: number,
): Promise<string> {
  let response;
  try {
    response = await ctx.http.request(`${ctx.localBase}/api/v1/desktop/capability/cloud-bridge`, {
      method: 'POST',
      headers: { authorization: `Bearer ${ctx.bridgeSecret}` },
      json: {
        cloud_base: trimTrailingSlashes(ctx.cloudBase),
        token: capabilityToken,
        expires_in: expiresIn,
        device_id: ctx.deviceId,
      },
      timeoutMs: 15_000,
    });
  } catch (error) {
    throw new Error(sessionStrings.hybridPushFailed(errorText(error)));
  }
  if (!response.ok) throw new Error(sessionStrings.hybridPushHttp(formatStatus(response.status)));
  return `expires_in=${expiresIn}s`;
}

export interface RevisionSlot {
  value: string | null;
}

/** Returns the capability lifetime in seconds; throws a phrased message on failure. */
export async function syncDesktopRuntimeOnce(
  ctx: BridgeContext,
  token: string,
  expected: number,
  modelRevision: RevisionSlot,
): Promise<number> {
  const { session } = ctx;
  const changed = () => new Error(sessionStrings.hybridSessionChanged);
  if (!session.isCurrent(expected, token)) throw changed();
  const issued = await issueCapabilityOnce(ctx.http, ctx.cloudBase, ctx.cookieName, token, ctx.deviceId);
  if (!session.isCurrent(expected, token)) throw changed();
  const models = await fetchModelPayload(ctx.http, ctx.cloudBase, issued.token, ctx.deviceId, modelRevision.value);
  // Logout invalidates first, then waits for these writes before clearing. Thus a
  // request already in flight cannot restore bridge state after logout cleanup.
  const release = await session.epoch.localWrite.lock();
  try {
    if (!session.isCurrent(expected, token)) throw changed();
    await pushCapabilityOnce(ctx, issued.token, issued.expiresIn);
    if (!session.isCurrent(expected, token)) throw changed();
    session.updateBridge(expected, (sync) => {
      sync.identity_ready = true;
      sync.error = null;
      sync.retrying = false;
    });
    ctx.notifyChanged();
    if (models) {
      await importModelsOnce(ctx.http, ctx.localBase, models.payload, ctx.bridgeSecret);
      if (!session.isCurrent(expected, token)) throw changed();
      console.error(sessionStrings.hybridModelsImportedLog(models.count, models.revision.slice(0, 12)));
      modelRevision.value = models.revision;
    }
    session.updateBridge(expected, (sync) => {
      sync.models_ready = true;
    });
    ctx.notifyChanged();
    return issued.expiresIn;
  } finally {
    release();
  }
}

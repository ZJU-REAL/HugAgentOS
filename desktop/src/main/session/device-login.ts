// Device-bound login transport and its in-memory state. No device
// credential is sent to the browser. The flow that drives it lives in login-flow.ts.
import crypto from 'node:crypto';
import { performance } from 'node:perf_hooks';
import type { DeviceLogin, DeviceLoginView } from '../contracts/index.ts';
import { CLOUD_REQUEST_TIMEOUT_MS, envelopeData, formatStatus, type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import { AsyncMutex } from './epoch.ts';

export interface Grant {
  request_id: string;
  confirm_code: string;
  expires_in: number;
  interval: number;
}

export interface Attempt {
  grant: Grant;
  secret: string;
  /** performance.now() deadline (Instant). */
  deadline: number;
  generation: number;
  epoch: number;
}

export type LoginErrorKind = 'unreachable' | 'expired' | 'failed';

export class LoginError extends Error {
  readonly kind: LoginErrorKind;
  constructor(kind: LoginErrorKind, message?: string) {
    super(
      kind === 'unreachable'
        ? sessionStrings.loginErrorUnreachable
        : kind === 'expired'
          ? sessionStrings.loginErrorExpired
          : (message ?? ''),
    );
    this.kind = kind;
    this.name = 'LoginError';
  }
}

const failed = (message: string) => new LoginError('failed', message);

export function newSecret(): string {
  try {
    return crypto.randomBytes(32).toString('hex');
  } catch {
    throw new Error(sessionStrings.loginSecretFailed);
  }
}

/** `<base>/?desktop_request=<id>`: the browser only ever sees the request id. */
export function browserUrl(base: string, grant: Grant): string {
  let url: URL;
  try {
    url = new URL(`${trimTrailingSlashes(base)}/`);
  } catch {
    throw new Error(sessionStrings.loginServerInvalid);
  }
  url.searchParams.append('desktop_request', grant.request_id);
  return url.toString();
}

function isU64(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

async function request(http: HttpClient, base: string, suffix: string, secret: string): Promise<Record<string, unknown>> {
  let response;
  try {
    response = await http.request(`${trimTrailingSlashes(base)}/api/v1/auth/desktop/requests${suffix}`, {
      method: 'POST',
      json: { device_secret: secret },
      timeoutMs: CLOUD_REQUEST_TIMEOUT_MS,
    });
  } catch {
    throw new LoginError('unreachable');
  }
  const status = response.status;
  if (status === 410) throw new LoginError('expired');
  if (status === 404) throw failed(sessionStrings.loginNotSupported);
  if (status === 429) throw failed(sessionStrings.loginTooFrequent);
  if (!response.ok) throw failed(sessionStrings.loginServiceUnavailable(formatStatus(status)));
  let body: unknown;
  try {
    body = response.json();
  } catch {
    throw failed(sessionStrings.loginResponseInvalidShort);
  }
  const data = envelopeData(body);
  if (data === undefined) throw failed(sessionStrings.loginResponseMissingData);
  return data;
}

export async function begin(http: HttpClient, base: string, secret: string): Promise<Grant> {
  const data = await request(http, base, '', secret);
  const { request_id, confirm_code, expires_in, interval } = data;
  if (typeof request_id !== 'string' || typeof confirm_code !== 'string' || !isU64(expires_in) || !isU64(interval)) {
    throw failed(sessionStrings.loginGrantInvalid);
  }
  if (
    expires_in === 0 ||
    expires_in > 600 ||
    interval === 0 ||
    Buffer.byteLength(request_id) !== 43 ||
    Buffer.byteLength(confirm_code) !== 8
  ) {
    throw failed(sessionStrings.loginGrantParamsInvalid);
  }
  return { request_id, confirm_code, expires_in, interval };
}

export function action(http: HttpClient, base: string, attempt: Attempt, name: string): Promise<Record<string, unknown>> {
  return request(http, base, `/${attempt.grant.request_id}/${name}`, attempt.secret);
}

/** Login controller: the DeviceLogin contract plus generation control. */
export interface DeviceLoginController extends DeviceLogin {
  generation(): number;
  invalidate(): void;
  matches(attempt: Attempt): boolean;
  readonly startLock: AsyncMutex;
  attempt: Attempt | null;
  setView(view: Partial<DeviceLoginView> & { status: string; message: string }): void;
  setMessage(message: string): void;
  setStatus(status: string): void;
}

export function createDeviceLogin(): DeviceLoginController {
  let generation = 0;
  let view: DeviceLoginView = { status: '', message: '', confirm_code: '' };

  return {
    generation: () => generation,
    invalidate() {
      generation += 1;
    },
    matches: (attempt) => generation === attempt.generation && performance.now() < attempt.deadline,
    startLock: new AsyncMutex(),
    attempt: null,
    view: () => ({ ...view }),
    setView(next) {
      view = { confirm_code: '', ...next };
    },
    setMessage(message) {
      view.message = message;
    },
    setStatus(status) {
      view.status = status;
    },
  };
}

// Device-bound login transport and its in-memory state. No device
// credential is sent to the browser. The flow that drives it lives in login-flow.ts.
import crypto from 'node:crypto';
import { performance } from 'node:perf_hooks';
import type { DeviceLogin, DeviceLoginView } from '../contracts/index.ts';
import { cloudJson, formatStatus, type CloudErrors, type HttpClient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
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

/**
 * `<base>/?desktop_request=<id>&desktop_scheme=<scheme>` for the trimmed `base`: the browser only
 * ever sees the request id, plus this client's URL scheme so the approval page can link back
 * to `<scheme>://auth/focus` without guessing the brand.
 */
export function browserUrl(base: string, grant: Grant, scheme: string): string {
  let url: URL;
  try {
    url = new URL(`${base}/`);
  } catch {
    throw new Error(sessionStrings.loginServerInvalid);
  }
  url.searchParams.append('desktop_request', grant.request_id);
  url.searchParams.append('desktop_scheme', scheme);
  return url.toString();
}

function isU64(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

/** 410 expired, 404 not supported, 429 throttled; everything else is phrased as unavailable. */
const loginErrors: CloudErrors = {
  request: () => new LoginError('unreachable'),
  status(status) {
    if (status === 410) return new LoginError('expired');
    if (status === 404) return failed(sessionStrings.loginNotSupported);
    if (status === 429) return failed(sessionStrings.loginTooFrequent);
    return failed(sessionStrings.loginServiceUnavailable(formatStatus(status)));
  },
  body: (_error, parsed) => failed(parsed ? sessionStrings.loginResponseMissingData : sessionStrings.loginResponseInvalidShort),
};

/** `base` is the trimmed server base. */
function request(http: HttpClient, base: string, suffix: string, secret: string): Promise<Record<string, unknown>> {
  return cloudJson(http, `${base}/api/v1/auth/desktop/requests${suffix}`, { method: 'POST', json: { device_secret: secret } }, loginErrors);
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

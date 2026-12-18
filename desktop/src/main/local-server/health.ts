// One `/health` round trip on loopback.
import http from 'node:http';
import { formatStatus } from '../net/index.ts';
import { localServerStrings as S } from '../strings/index.ts';

/** The `service` the backend's `/health` reports (src/backend/api/health.py): part of the
 *  protocol, the same for every brand. */
export const LOCAL_SERVICE_NAME = 'hugagent';

/** A busy backend (capability sync, a long tool call) can answer late; that is not an outage. */
export const HEALTH_PROBE_TIMEOUT_MS = 5_000;

/** Resolves when the local service answers as itself; rejects with the reason otherwise. */
export function probeHealth(base: string, timeoutMs = HEALTH_PROBE_TIMEOUT_MS): Promise<void> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const fail = (reason: string): void => {
      if (settled) return;
      settled = true;
      reject(new Error(reason));
    };
    const request = http.get(`${base}/health`, { agent: false, headers: { connection: 'close' } }, (response) => {
      const status = response.statusCode ?? 0;
      if (status < 200 || status >= 300) {
        response.resume();
        fail(`HTTP ${formatStatus(status)}`);
        return;
      }
      const chunks: Buffer[] = [];
      response.on('data', (chunk: Buffer) => chunks.push(chunk));
      response.on('error', (error) => fail(`${S.healthRequestFailed}${error.message}`));
      response.on('end', () => {
        let service: unknown;
        try {
          service = (JSON.parse(Buffer.concat(chunks).toString('utf8')) as { service?: unknown })?.service;
        } catch {
          service = undefined;
        }
        if (service === LOCAL_SERVICE_NAME) {
          settled = true;
          clearTimeout(timer);
          resolve();
        } else {
          fail(S.healthNotLocalService);
        }
      });
    });
    const timer = setTimeout(() => {
      fail(S.healthTimeout(timeoutMs / 1000));
      request.destroy();
    }, timeoutMs);
    request.on('error', (error: NodeJS.ErrnoException) => {
      clearTimeout(timer);
      if (error.code === 'ECONNREFUSED' || error.code === 'ECONNRESET' || error.code === 'EHOSTUNREACH') fail(S.healthConnectFailed);
      else fail(`${S.healthRequestFailed}${error.message}`);
    });
    request.on('close', () => clearTimeout(timer));
  });
}

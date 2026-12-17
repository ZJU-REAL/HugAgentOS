// One bounded JSON call to the cloud (or the local backend): request → status → JSON →
// `{ data: {…} }` envelope, each failure phrased by the caller.
import { errorText } from '../util/errors.ts';
import { formatStatus, type HttpClient, type HttpRequestOptions, type HttpResponse } from './http-client.ts';
import { CLOUD_REQUEST_TIMEOUT_MS } from '../constants.ts';

/** How one call site words its failures. */
export interface CloudErrors {
  /** No response arrived (connect, timeout, network). */
  request(error: unknown): Error;
  /** A status outside 2xx (and outside `allow`). */
  status(status: number): Error;
  /** A 2xx body that is not JSON (`parsed` false) or not a `{ data: {…} }` envelope (`parsed` true). */
  body(error: unknown, parsed: boolean): Error;
}

/** CloudErrors from the usual "request failed: …", "HTTP 404 Not Found", "parse failed: …" strings. */
export function phrasedErrors(
  request: (error: string) => string,
  status: (status: string) => string,
  body: (error: string) => string = (error) => error,
): CloudErrors {
  return {
    request: (error) => new Error(request(errorText(error))),
    status: (code) => new Error(status(formatStatus(code))),
    body: (error) => new Error(body(errorText(error))),
  };
}

export interface CloudRequestOptions extends HttpRequestOptions {
  /** Non-2xx statuses handed back instead of thrown (e.g. 304). */
  allow?: number[];
}

/** Sends the request; resolves with any 2xx (or allowed) response. `timeoutMs` defaults to the cloud budget. */
export async function cloudSend(
  http: HttpClient,
  url: string,
  options: CloudRequestOptions,
  errors: Pick<CloudErrors, 'request' | 'status'>,
): Promise<HttpResponse> {
  const { allow, ...request } = options;
  let response: HttpResponse;
  try {
    response = await http.request(url, { timeoutMs: CLOUD_REQUEST_TIMEOUT_MS, ...request });
  } catch (error) {
    throw errors.request(error);
  }
  if (!response.ok && !allow?.includes(response.status)) throw errors.status(response.status);
  return response;
}

/** The `data` object of a `{ data: {…} }` envelope, or undefined for any other shape. */
export function envelopeData(body: unknown): Record<string, unknown> | undefined {
  if (body === null || typeof body !== 'object' || !('data' in body)) return undefined;
  const data = (body as { data: unknown }).data;
  return data !== null && typeof data === 'object' && !Array.isArray(data) ? (data as Record<string, unknown>) : undefined;
}

/** The envelope's `data` object of a received response. */
export function responseData(response: HttpResponse, errors: Pick<CloudErrors, 'body'>): Record<string, unknown> {
  let body: unknown;
  try {
    body = response.json();
  } catch (error) {
    throw errors.body(error, false);
  }
  const data = envelopeData(body);
  if (data === undefined) throw errors.body(new Error('response has no data object'), true);
  return data;
}

/** `cloudSend` + `responseData`. */
export async function cloudJson(
  http: HttpClient,
  url: string,
  options: HttpRequestOptions,
  errors: CloudErrors,
): Promise<Record<string, unknown>> {
  return responseData(await cloudSend(http, url, options, errors), errors);
}

/**
 * The one place that turns `VITE_API_BASE_URL` into the API base URL ('/api' by default).
 * Trimmed and without a trailing slash, so callers can always write `${API_BASE}/v1/...`.
 */
export const API_BASE: string =
  ((import.meta.env.VITE_API_BASE_URL as string | undefined) || '').trim().replace(/\/+$/, '') || '/api';

/** Build a direct download URL for an artifact file. */
export const buildFileUrl = (fileId: string): string =>
  `${API_BASE}/files/${fileId}`;

// prefs.json (close_action, ui_zoom).
import fs from 'node:fs';
import path from 'node:path';
import type { Prefs } from '../contracts/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { atomicWrite } from '../util/fs.ts';

export type CloseAction = 'minimize' | 'exit';

interface StoredPrefs {
  close_action: CloseAction | null;
  ui_zoom: number | null;
}

/** Zoom ladder bounds and the default zoom. */
export const DEFAULT_ZOOM = 1.0;
export const ZOOM_MIN = 0.5;
export const ZOOM_MAX = 3.0;

/** Unset or non-finite → 1.0, otherwise clamped to the step range. */
export function sanitizeZoom(value: number | null | undefined): number {
  if (value === null || value === undefined || !Number.isFinite(value)) return DEFAULT_ZOOM;
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, value));
}

/** An invalid field type discards the whole file (all defaults). */
export function parsePrefs(text: string): StoredPrefs {
  const empty: StoredPrefs = { close_action: null, ui_zoom: null };
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return empty;
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return empty;
  const raw = value as Record<string, unknown>;
  const out: StoredPrefs = { ...empty };
  if (raw.close_action !== undefined && raw.close_action !== null) {
    if (raw.close_action !== 'minimize' && raw.close_action !== 'exit') return empty;
    out.close_action = raw.close_action;
  }
  if (raw.ui_zoom !== undefined && raw.ui_zoom !== null) {
    if (typeof raw.ui_zoom !== 'number') return empty;
    out.ui_zoom = raw.ui_zoom;
  }
  return out;
}

/** Compact JSON, fixed field order, zoom always written with a fraction (byte-identical to 1.0.x). */
export function serializePrefs(prefs: StoredPrefs): string {
  const zoom = prefs.ui_zoom === null ? 'null' : Number.isInteger(prefs.ui_zoom) ? `${prefs.ui_zoom}.0` : JSON.stringify(prefs.ui_zoom);
  return `{"close_action":${JSON.stringify(prefs.close_action)},"ui_zoom":${zoom}}`;
}

export function createPrefs(paths: { configDir: string }): Prefs {
  const dir = paths.configDir;
  const file = path.join(dir, 'prefs.json');

  function read(): StoredPrefs {
    try {
      return parsePrefs(fs.readFileSync(file, 'utf8'));
    } catch {
      return { close_action: null, ui_zoom: null };
    }
  }

  // Synchronous read-modify-write: the Node main thread already serializes it.
  function update(change: (prefs: StoredPrefs) => void): void {
    const prefs = read();
    change(prefs);
    try {
      atomicWrite(file, serializePrefs(prefs), { mode: 0o600 });
    } catch (error) {
      console.error(sessionStrings.prefsWriteFailed(errorText(error)));
    }
  }

  return {
    loadCloseAction: () => read().close_action,
    saveCloseAction(action) {
      update((p) => {
        p.close_action = action;
      });
    },
    loadUiZoom: () => sanitizeZoom(read().ui_zoom),
    saveUiZoom(zoom) {
      update((p) => {
        p.ui_zoom = zoom;
      });
    },
  };
}

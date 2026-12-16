// prefs.json (close_action, ui_zoom). Read once, kept in memory; changes are written in the
// background after a short quiet period (a Ctrl+wheel zoom is many saves) and flushed on exit.
import fs from 'node:fs';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import type { Prefs } from '../contracts/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { atomicWriteAsync } from '../util/fs.ts';

type CloseAction = 'minimize' | 'exit';

interface StoredPrefs {
  close_action: CloseAction | null;
  ui_zoom: number | null;
}

/** Quiet period before a change is written. */
export const PREFS_WRITE_DELAY_MS = 500;

/** An invalid field type discards the whole file (all defaults). */
function parsePrefs(text: string): StoredPrefs {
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

export function createPrefs(paths: { configDir: string }, options: { writeDelayMs?: number } = {}): Prefs {
  const dir = paths.configDir;
  const file = path.join(dir, 'prefs.json');
  const delay = options.writeDelayMs ?? PREFS_WRITE_DELAY_MS;
  let cached: StoredPrefs | null = null;
  let timer: NodeJS.Timeout | null = null;
  // Writes run one after another, so an older snapshot never lands after a newer one.
  let writing: Promise<void> = Promise.resolve();

  function current(): StoredPrefs {
    if (!cached) {
      try {
        cached = parsePrefs(fs.readFileSync(file, 'utf8'));
      } catch {
        cached = { close_action: null, ui_zoom: null };
      }
    }
    return cached;
  }

  function persist(): Promise<void> {
    writing = writing.then(async () => {
      const bytes = Buffer.from(JSON.stringify(current()), 'utf8');
      try {
        await mkdir(dir, { recursive: true });
        await atomicWriteAsync(file, bytes, { mode: 0o600 });
      } catch (error) {
        console.error(sessionStrings.prefsWriteFailed(errorText(error)));
      }
    });
    return writing;
  }

  function update(change: (prefs: StoredPrefs) => void): void {
    change(current());
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      void persist();
    }, delay);
  }

  return {
    loadCloseAction: () => current().close_action,
    saveCloseAction(action) {
      update((p) => {
        p.close_action = action;
      });
    },
    loadUiZoom: () => current().ui_zoom,
    saveUiZoom(zoom) {
      update((p) => {
        p.ui_zoom = zoom;
      });
    },
    /** Writes a change still waiting for its timer; resolves once queued writes landed. */
    flush() {
      if (!timer) return writing;
      clearTimeout(timer);
      timer = null;
      return persist();
    },
  };
}

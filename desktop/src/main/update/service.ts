// Background prefetch and the user's "检查更新…" flow (ask → progress → install).
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import type { UpdateDeps, UpdateService } from '../contracts/index.ts';
import { updateStrings as t } from '../strings/update.ts';
import { errorText } from '../util/errors.ts';
import { findUpdate, privateVerifiedCopy } from './check.ts';
import { sweepStaleInstallers } from './cleanup.ts';
import type { UpdateOffer } from './manifest.ts';
import { parsePublicKey } from './minisign.ts';
import { startMonitor } from './monitor.ts';
import { FetchError, fetchPackage, prune, staged, stagingKey, type FetchFn, type Mode } from './staging.ts';
import * as state from './state.ts';

/** Background downloads start at a random moment in this window after a release notice. */
export const PREFETCH_SPREAD_MS = 30 * 60_000;
/** A busy release source (429/503) is retried after 5–15 minutes, a bounded number of times. */
export const BUSY_RETRY_MIN_MS = 5 * 60_000;
export const BUSY_RETRY_JITTER_MS = 10 * 60_000;
export const BUSY_RETRIES = 6;

export interface ServiceOptions {
  fetch?: FetchFn;
  /** Test hook; the brand's updater public key otherwise. */
  publicKey?: string;
  random?: () => number;
  /** Cancellable wait; resolves false when `signal` aborted first. */
  wait?: (ms: number, signal: AbortSignal) => Promise<boolean>;
  tempDir?: string;
}

async function defaultWait(ms: number, signal: AbortSignal): Promise<boolean> {
  try {
    await delay(ms, undefined, { signal, ref: false });
    return true;
  } catch (error) {
    if (signal.aborted) return false;
    throw error;
  }
}

export function createService(deps: UpdateDeps, options: ServiceOptions = {}): UpdateService & {
  prefetch(): Promise<void>;
} {
  const kind = deps.bundleKind;
  const publicKey = options.publicKey ?? deps.brand.updaterPublicKey;
  const random = options.random ?? Math.random;
  const wait = options.wait ?? defaultWait;
  const jitter = (max: number) => Math.floor(random() * max);
  const dir = join(deps.paths.cacheDir, 'updates');
  const title = t.dialogTitle(deps.brand.name);
  const current = () => state.status().current_version;
  let stopMonitor: (() => void) | null = null;
  state.initStatus(deps.brand.appVersion);

  const find = () => findUpdate({
    updateBase: deps.updateBase, target: deps.target, currentVersion: deps.brand.appVersion,
    ...(options.fetch ? { fetch: options.fetch } : {}),
  });
  const open = (offer: UpdateOffer) => {
    // An unusable updater public key counts as a missing updater configuration.
    try {
      parsePublicKey(publicKey);
    } catch {
      throw new Error(t.missingConfig);
    }
    const key = stagingKey(offer.version, offer.url, offer.signature);
    prune(dir, key);
    return key;
  };
  const fetchOffer = (offer: UpdateOffer, key: string, mode: Mode, progress?: (d: number, total: number | null) => void) =>
    fetchPackage({
      url: offer.url, signature: offer.signature, publicKey,
      ...(options.fetch ? { fetch: options.fetch } : {}),
    }, dir, key, mode, progress);
  // Once per process: later checks share the first sweep.
  let swept: Promise<void> | undefined;
  const sweep = () => (swept ??= sweepStaleInstallers(deps.brand.name, options.tempDir));
  const reportError = async (text: string) => {
    console.error(`[update] ${text}`);
    const body = t.errorBody(current(), text);
    await deps.shell.showError(title, body);
  };

  /** Checks for a release and stages its package in the background. Never asks or installs. */
  const prefetch = () => state.withStage(async () => {
    const preempted = state.preemption();
    sweep();
    let offer: UpdateOffer | null;
    try {
      offer = await find();
    } catch (error) {
      return console.error(`[update] ${errorText(error)}`);
    }
    state.setAvailable(offer?.version ?? null);
    if (!offer) return prune(dir, null);
    let key: string;
    try {
      key = open(offer);
    } catch (error) {
      return console.error(`[update] ${errorText(error)}`);
    }
    if (staged(dir, key)) return;
    let delay = jitter(PREFETCH_SPREAD_MS);
    for (let attempt = 0; attempt <= BUSY_RETRIES; attempt += 1) {
      if (!(await wait(delay, preempted))) return;
      try {
        await fetchOffer(offer, key, { kind: 'background', preempted });
        return;
      } catch (error) {
        if (error instanceof FetchError && error.kind === 'cancelled') return;
        if (error instanceof FetchError && error.kind === 'busy') {
          delay = BUSY_RETRY_MIN_MS + jitter(BUSY_RETRY_JITTER_MS);
          continue;
        }
        return console.error(`[update] ${t.prefetchFailed(errorText(error))}`);
      }
    }
  });

  async function offerUpdate(offer: UpdateOffer): Promise<void> {
    state.setAvailable(offer.version);
    let key: string;
    try {
      key = open(offer);
    } catch (error) {
      return reportError(t.stagingDirFailed(errorText(error)));
    }
    const ready = staged(dir, key);
    const info = t.versionAvailable(current(), offer.version);
    const question = ready ? t.askInstallStaged : t.askDownload;
    const body = offer.notes.trim() ? `${info}\n\n${offer.notes}\n\n${question}` : `${info}\n\n${question}`;
    if (!(await deps.shell.confirm(title, body, t.updateNow, t.later))) return;

    const progress = deps.shell.updateProgress;
    // A window that cannot be built → 创建窗口失败; a page that does not load
    // rejects with the shell's own text (等待更新页面加载失败).
    let shown: unknown;
    try {
      shown = progress.show();
    } catch (error) {
      progress.close();
      return reportError(t.progressWindowFailed(t.windowCreateFailed(errorText(error))));
    }
    try {
      await shown;
    } catch (error) {
      progress.close();
      return reportError(t.progressWindowFailed(errorText(error)));
    }
    let pkg = ready;
    if (!pkg) {
      // Refresh on a percent change or every 100 ms; -1 is the indeterminate state.
      let shown: { pct: number; at: number } | null = null;
      try {
        pkg = await fetchOffer(offer, key, { kind: 'foreground' }, (downloaded, total) => {
          const known = total !== null && total > 0 ? total : null;
          const pct = known ? Math.min(100, Math.max(0, Math.floor((downloaded / known) * 100))) : -1;
          if (shown && shown.pct === pct && Date.now() - shown.at < 100) return;
          shown = { pct, at: Date.now() };
          progress.set({
            phase: 'download', percent: pct,
            downloadedMb: Math.round((downloaded / 1_048_576) * 10) / 10,
            totalMb: Math.round(((known ?? 0) / 1_048_576) * 10) / 10,
          });
        });
      } catch (error) {
        progress.close();
        return reportError(t.downloadFailed(errorText(error)));
      }
    }
    try {
      const verified = await privateVerifiedCopy(pkg, offer, publicKey, deps.brand.name, kind, options.tempDir);
      progress.set({ phase: 'done' });
      await deps.install(verified);
    } catch (error) {
      progress.close();
      await reportError(t.installFailed(errorText(error)));
    }
  }

  /** The user's request: stops the background prefetch, asks, then installs. */
  async function checkInteractive(): Promise<void> {
    const guard = state.begin();
    if (!guard) {
      await deps.shell.showInfo(title, t.busy(current()));
      return;
    }
    state.preemptBackground();
    try {
      await state.withStage(async () => {
        sweep();
        let offer: UpdateOffer | null;
        try {
          offer = await find();
        } catch (error) {
          return reportError(errorText(error));
        }
        if (!offer) {
          state.setAvailable(null);
          prune(dir, null);
          return deps.shell.showInfo(title, t.versionNone(current()));
        }
        await offerUpdate(offer);
      });
    } finally {
      guard.release();
    }
  }

  return {
    prefetch,
    checkInteractive,
    start() {
      stopMonitor ??= startMonitor({
        base: deps.updateBase, check: prefetch, ...(options.fetch ? { fetch: options.fetch } : {}),
      });
    },
    stop() {
      stopMonitor?.();
      stopMonitor = null;
    },
  };
}

// shared/update-progress.html page API. Pure: no electron import.

export interface UpdateProgressState {
  /** 'download' | 'done' | 'fail' (update-packaging); 'downloading'/'installing'/'failed'/'error' accepted too. */
  phase: string;
  /** -1 = indeterminate. */
  percent?: number;
  message?: string;
  downloadedMb?: number;
  totalMb?: number;
}

/** __set(pct, downloadedMb, totalMb), __done(msg), __fail(msg); undefined msg → page default text. */
export function progressScript(state: UpdateProgressState): string {
  const msg = state.message === undefined ? '' : JSON.stringify(state.message);
  if (state.phase === 'done' || state.phase === 'installing') return `window.__done&&window.__done(${msg})`;
  if (state.phase === 'fail' || state.phase === 'failed' || state.phase === 'error') return `window.__fail&&window.__fail(${msg})`;
  const raw = state.percent ?? 0;
  const pct = raw < 0 ? -1 : Math.min(100, Math.round(raw));
  return `window.__set&&window.__set(${pct},${(state.downloadedMb ?? 0).toFixed(1)},${(state.totalMb ?? 0).toFixed(1)})`;
}

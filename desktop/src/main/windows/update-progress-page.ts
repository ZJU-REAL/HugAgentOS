// shared/update-progress.html page API. Pure: no electron import.

export interface UpdateProgressState {
  phase: 'download' | 'done';
  /** -1 = indeterminate. */
  percent?: number;
  downloadedMb?: number;
  totalMb?: number;
}

/** __set(pct, downloadedMb, totalMb) or __done() with the page's own text. */
export function progressScript(state: UpdateProgressState): string {
  if (state.phase === 'done') return 'window.__done&&window.__done()';
  const raw = state.percent ?? 0;
  const pct = raw < 0 ? -1 : Math.min(100, Math.round(raw));
  return `window.__set&&window.__set(${pct},${(state.downloadedMb ?? 0).toFixed(1)},${(state.totalMb ?? 0).toFixed(1)})`;
}

/** A version of a text file this page has seen since it was opened. Kept in memory only. */
export interface FileVersion {
  at: number;
  content: string;
  source: 'opened' | 'saved' | 'changed';
}

import { useCanvasStore } from '../../../stores/canvasStore';

const MAX_VERSIONS = 10;
const versions = new Map<string, FileVersion[]>();

// Each entry keeps up to MAX_VERSIONS full copies of a file. Release them once the
// tab is gone (closeTab / resetSidebar); closeCanvas keeps its tabs, and so the history.
useCanvasStore.subscribe((state, previous) => {
  if (state.tabs === previous.tabs || versions.size === 0) return;
  const open = new Set(state.tabs.map((tab) => tab.id));
  for (const tabId of versions.keys()) if (!open.has(tabId)) versions.delete(tabId);
});

/** Record the content the server has now; returns every version seen, oldest first. */
export function recordVersion(tabId: string, content: string, saved = false): FileVersion[] {
  const seen = versions.get(tabId) ?? [];
  if (seen.at(-1)?.content === content) return seen;
  const source = !seen.length ? 'opened' : saved ? 'saved' : 'changed';
  // The first version stays: it is what “since I opened it” compares with.
  const next = [...(seen.length >= MAX_VERSIONS ? [seen[0], ...seen.slice(2)] : seen), { at: Date.now(), content, source } as FileVersion];
  versions.set(tabId, next);
  return next;
}

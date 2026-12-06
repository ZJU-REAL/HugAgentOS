// Only the engine is in the boot bundle. The common grammars (about 160 KB) load the first time
// code asks for a language, and the full set only when a language is still missing after that.
// All three entry points share one registry (highlight.js/lib/core), so loading a set upgrades it in place.
import hljs from 'highlight.js/lib/core';
import { useSyncExternalStore } from 'react';

let revision = 0;
let stage: 0 | 1 | 2 = 0;
let loading: Promise<void> | undefined;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};
const snapshot = () => revision;

function loadNextSet(): Promise<void> {
  loading ??= (stage === 0 ? import('highlight.js/lib/common') : import('highlight.js')).then(() => {
    stage = stage === 0 ? 1 : 2;
    loading = undefined;
    revision += 1;
    listeners.forEach(listener => listener());
  }, error => { loading = undefined; throw error; });
  return loading;
}

/** Resolves once `language` is registered, or every grammar is (no language: the full set). */
export async function ensureLanguage(language?: string): Promise<void> {
  while (stage < 2 && !(language && hljs.getLanguage(language))) await loadNextSet();
}

/** Readable code renders at once; highlighting follows when its grammar arrives. */
export function requestLanguage(language: string): void {
  if (!language || hljs.getLanguage(language) || stage === 2) return;
  ensureLanguage(language).catch(() => { /* Keep readable escaped text on a failed chunk load. */ });
}

export function useSyntaxHighlighting(): number {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

export default hljs;

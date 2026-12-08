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
/** Changes whenever more grammars are registered (highlighted output may differ after it). */
export const syntaxHighlightRevision = () => revision;

// Two separate functions on purpose: Vite gives a `cond ? import(a) : import(b)` expression a single
// preload list covering both targets, so loading the common set also preloaded the full set
// (~780 KB, ~250 KB gzip) on every page that showed a code block.
const loadCommonSet = () => import('highlight.js/lib/common');
const loadFullSet = () => import('highlight.js');

function loadNextSet(): Promise<void> {
  loading ??= (stage === 0 ? loadCommonSet() : loadFullSet()).then(() => {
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
  return useSyncExternalStore(subscribe, syntaxHighlightRevision, syntaxHighlightRevision);
}

export default hljs;

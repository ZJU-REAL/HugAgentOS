import { scrollIntoPane, type FindSource } from '../canvasDocument';
import { findTextMatches } from './textSearch';

/** Find over whatever DOM the renderer produced (docx, markdown, code, editors). */
export function domFindSource(root: HTMLElement): FindSource {
  return {
    search: async (query) => findTextMatches(root, query).map(({ range, text }) => ({
      text,
      range: () => range,
      reveal: async () => scrollIntoPane(range),
    })),
    subscribe: (listener) => {
      const observer = new MutationObserver(listener);
      observer.observe(root, { childList: true, subtree: true, characterData: true });
      return () => observer.disconnect();
    },
  };
}

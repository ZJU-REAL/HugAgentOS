import { useLayoutEffect, useState, type RefObject } from 'react';

/** Room for the “N more” button, the new-tab button and the gaps around them. */
const RESERVED = 140;

/**
 * How many tabs fit in the strip, in order. The active tab always counts, so a tab opened
 * last never hides behind the menu. `key` must change with anything that changes widths.
 */
export function useTabOverflow(listRef: RefObject<HTMLElement | null>, activeIndex: number, key: string): ReadonlySet<number> {
  const [hidden, setHidden] = useState<ReadonlySet<number>>(new Set());
  useLayoutEffect(() => {
    const list = listRef.current;
    const strip = list?.parentElement;
    if (!list || !strip) return;
    const measure = () => {
      list.classList.add('is-measuring');
      const widths = Array.from(list.children, (tab) => (tab as HTMLElement).offsetWidth + 4);
      list.classList.remove('is-measuring');
      const actions = strip.querySelector<HTMLElement>('.jx-canvasTabs-actions')?.offsetWidth ?? 0;
      const total = widths.reduce((sum, width) => sum + width, 0);
      const next = new Set<number>();
      if (total > strip.clientWidth - actions - 44) {
        let room = strip.clientWidth - actions - RESERVED - (widths[activeIndex] ?? 0);
        let full = false;
        widths.forEach((width, index) => {
          if (index === activeIndex) return;
          room -= width;
          full ||= room < 0;
          if (full) next.add(index);
        });
      }
      setHidden((current) => current.size === next.size && [...next].every((index) => current.has(index)) ? current : next);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(strip);
    return () => observer.disconnect();
  }, [listRef, activeIndex, key]);
  return hidden;
}

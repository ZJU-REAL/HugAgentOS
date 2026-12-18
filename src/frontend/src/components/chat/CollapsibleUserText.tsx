import { useLayoutEffect, useRef, useState, type Ref } from 'react';
import { UserMarkdownBlock } from './UserMarkdownBlock';
import { t } from '../../i18n';

// Bubble paragraphs are 1.76em per line (common.css .jx-md p). Folded, the text shows 8 lines
// (.jx-userCollapse.is-collapsed); only text longer than 12 lines is folded, so a message one or
// two lines over never hides just those lines behind a button.
const LINE_EM = 1.76;
const COLLAPSE_ABOVE_LINES = 12;

interface CollapsibleUserTextProps {
  text: string;
  className?: string;
  /** The rendered text alone, without the fold or its toggle (for copying its HTML). */
  contentRef?: Ref<HTMLDivElement>;
}

/** A long user message starts folded with a fade; "查看更多" shows all of it. */
export function CollapsibleUserText({ text, className, contentRef }: CollapsibleUserTextProps) {
  const clipRef = useRef<HTMLDivElement>(null);
  const [long, setLong] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useLayoutEffect(() => {
    // Measure the full text, not the clipped box: its height follows the bubble width
    // (window or side panel resized) while the clipped box stays at the folded height.
    const content = clipRef.current?.firstElementChild as HTMLElement | null;
    if (!content) return;
    const measure = () => {
      const fontPx = parseFloat(getComputedStyle(content).fontSize) || 14;
      setLong(content.offsetHeight > fontPx * LINE_EM * COLLAPSE_ABOVE_LINES);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(content);
    return () => observer.disconnect();
  }, [text]);

  const collapsed = long && !expanded;
  return (
    <>
      <div ref={clipRef} className={`jx-userCollapse${collapsed ? ' is-collapsed' : ''}`}>
        <UserMarkdownBlock ref={contentRef} className={className} text={text} />
      </div>
      {long && (
        <button
          type="button"
          className="jx-userCollapse-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? t('收起') : t('查看更多')}
        </button>
      )}
    </>
  );
}

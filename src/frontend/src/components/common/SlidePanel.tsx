import { AnimatePresence, animate, motion, usePresence, useReducedMotion } from 'motion/react';
import { useLayoutEffect, useRef } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { DUR, EASE, SLIDE_EASE } from '../../utils/motionTokens';

export type SlidePanelMode = 'expand' | 'slide';

interface SlidePanelProps {
  show: boolean;
  panelKey: string;
  children?: ReactNode;
  className?: string;
  /** `expand` (default): the panel grows from 0 to its natural width beside the
   * conversation, which shrinks with it. `slide`: fade plus a short x offset. */
  mode?: SlidePanelMode;
  /** Slide offset; also used when expand falls back to slide (overlay layouts). */
  x?: number;
  /** Slide duration in seconds; expand always uses the motion tokens. */
  duration?: number;
}

/* display:contents cannot be used — it generates no box, so opacity/transform/width
 * all stop working. This participates in the row layout as a real flex child; width
 * comes from the optional slot class or the inner panel. */
const FRAME_STYLE: CSSProperties = { display: 'flex', flex: 'none', height: '100%', minWidth: 0 };

export function SlidePanel({ show, panelKey, children, className, mode = 'expand', x = 24, duration = 0.25 }: SlidePanelProps) {
  return (
    <AnimatePresence>
      {show && (mode === 'expand'
        ? <ExpandFrame key={panelKey} className={className} x={x} duration={duration}>{children}</ExpandFrame>
        : (
          <motion.div
            key={panelKey}
            className={className}
            initial={{ opacity: 0, x }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x, transition: { duration: duration * 0.7, ease: EASE.exit } }}
            transition={{ duration, ease: SLIDE_EASE }}
            style={FRAME_STYLE}
          >
            {children}
          </motion.div>
        ))}
    </AnimatePresence>
  );
}

type FrameMotion = 'expand' | 'slide' | 'fade';

/** Whether the frame is out of flow (mobile / narrow workspace / fullscreen all make the
 * slot `position:absolute` and cover the primary pane). Growing its width there would
 * only wipe across the screen, so those layouts keep the slide. Reading the computed
 * position keeps the breakpoint decision in CSS. */
function coversSiblings(el: HTMLElement) {
  const position = getComputedStyle(el).position;
  return position === 'absolute' || position === 'fixed';
}

/** Keep the content at a fixed width while the frame clips it, so Markdown, tables,
 * spreadsheets and split panes don't reflow on every frame. */
function pin(el: HTMLElement, width: number) {
  el.style.overflow = 'hidden';
  for (const child of Array.from(el.children)) {
    if (child instanceof HTMLElement) child.style.minWidth = `${width}px`;
  }
}

/** Hand the width back to CSS (slot clamp, drag-to-resize, the panel's own width). */
function release(el: HTMLElement) {
  el.style.width = '';
  el.style.overflow = '';
  for (const child of Array.from(el.children)) {
    if (child instanceof HTMLElement) child.style.minWidth = '';
  }
}

function ExpandFrame({ children, className, x, duration }: {
  children: ReactNode; className?: string; x: number; duration: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [isPresent, safeToRemove] = usePresence();
  const reduceMotion = useReducedMotion();
  const entered = useRef(false);
  const run = useRef(0);
  // Read the latest values without re-running the presence effect (a re-run would
  // restart the enter animation on an ordinary re-render).
  const latest = useRef({ safeToRemove, reduceMotion, x, duration });
  // Declared before the presence effect so it runs first in the same commit.
  useLayoutEffect(() => { latest.current = { safeToRemove, reduceMotion, x, duration }; });

  // Only presence changes animate. Fullscreen and other class changes re-render the
  // frame without re-running this, so they stay instant.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const token = ++run.current;
    const current = () => token === run.current;
    const { reduceMotion, x, duration } = latest.current;
    const kind: FrameMotion = reduceMotion ? 'fade' : coversSiblings(el) ? 'slide' : 'expand';
    el.dataset.panelMotion = kind;
    el.dataset.panelPhase = isPresent ? 'entering' : 'exiting';
    let controls: { stop: () => void } | undefined;

    if (isPresent) {
      const reentering = entered.current;
      entered.current = true;
      const done = () => {
        if (!current()) return;
        release(el);
        el.style.opacity = '';
        el.style.transform = '';
        el.dataset.panelPhase = 'open';
      };
      if (kind === 'expand') {
        // Re-entering mid-exit continues from the visible width; a first mount starts at 0.
        const from = reentering ? el.getBoundingClientRect().width : 0;
        release(el);
        el.style.opacity = '';
        el.style.transform = '';
        const target = el.getBoundingClientRect().width;
        if (target < 1) { done(); return; }
        pin(el, target);
        el.style.width = `${from}px`;
        controls = animate(el, { width: [`${from}px`, `${target}px`] }, { duration: DUR.slow, ease: EASE.brandOut });
      } else if (kind === 'slide') {
        release(el);
        el.style.opacity = '0';
        controls = animate(el, { opacity: [0, 1], x: [x, 0] }, { duration, ease: SLIDE_EASE });
      } else {
        release(el);
        el.style.opacity = '0';
        controls = animate(el, { opacity: [0, 1] }, { duration: DUR.fast, ease: EASE.standard });
      }
      void Promise.resolve(controls).then(done);
    } else {
      const finish = () => { if (current()) latest.current.safeToRemove?.(); };
      if (kind === 'expand') {
        const from = el.getBoundingClientRect().width;
        pin(el, from);
        el.style.width = `${from}px`;
        controls = animate(el, { width: `${0}px` }, { duration: DUR.slow * 0.7, ease: EASE.exit });
      } else if (kind === 'slide') {
        controls = animate(el, { opacity: 0, x }, { duration: duration * 0.7, ease: EASE.exit });
      } else {
        controls = animate(el, { opacity: 0 }, { duration: DUR.fast * 0.7, ease: EASE.exit });
      }
      void Promise.resolve(controls).then(finish);
    }
    return () => { controls?.stop(); };
  }, [isPresent]);

  return <div ref={ref} className={className} style={FRAME_STYLE}>{children}</div>;
}

import { useLayoutEffect, useRef, type CSSProperties, type ReactNode } from 'react';
import { AnimatePresence, animate, motion, usePresence, useReducedMotion } from 'motion/react';
import { DUR, EASE } from '../../utils/motionTokens';

const FRAME_STYLE: CSSProperties = { display: 'flex', flex: 'none', height: '100%', minWidth: 0 };
const coversSiblings = (el: HTMLElement) => { const pos = getComputedStyle(el).position; return pos === 'absolute' || pos === 'fixed'; };

function pin(el: HTMLElement, width: number) {
  el.style.overflow = 'hidden';
  for (const child of Array.from(el.children)) if (child instanceof HTMLElement) child.style.minWidth = `${width}px`;
}

function release(el: HTMLElement) {
  el.style.width = ''; el.style.overflow = '';
  for (const child of Array.from(el.children)) if (child instanceof HTMLElement) child.style.minWidth = '';
}

export function SlidePanel({ show, panelKey, children, className, mode = 'expand', x = 24, duration = 0.25 }: {
  show: boolean; panelKey: string; children?: ReactNode; className?: string; mode?: 'expand' | 'slide'; x?: number; duration?: number;
}) {
  return (
    <AnimatePresence>
      {show && (mode === 'expand'
        ? <ExpandFrame key={panelKey} className={className} x={x} duration={duration}>{children}</ExpandFrame>
        : (
          <motion.div key={panelKey} className={className} initial={{ opacity: 0, x }} animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x, transition: { duration: duration * 0.7, ease: EASE.exit } }}
            transition={{ duration, ease: EASE.brandOut }} style={FRAME_STYLE}>
            {children}
          </motion.div>
        ))}
    </AnimatePresence>
  );
}

function ExpandFrame({ children, className, x, duration }: { children: ReactNode; className?: string; x: number; duration: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const [isPresent, safeToRemove] = usePresence();
  const reduceMotion = useReducedMotion();
  const entered = useRef(false);
  const run = useRef(0);
  const latest = useRef({ safeToRemove, reduceMotion, x, duration });
  useLayoutEffect(() => { latest.current = { safeToRemove, reduceMotion, x, duration }; });

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const token = ++run.current;
    const current = () => token === run.current;
    const { reduceMotion: rm, x: ox, duration: dur } = latest.current;
    const kind = rm ? 'fade' : coversSiblings(el) ? 'slide' : 'expand';
    el.dataset.panelMotion = kind;
    el.dataset.panelPhase = isPresent ? 'entering' : 'exiting';
    let controls: { stop: () => void } | undefined;

    if (isPresent) {
      const reentering = entered.current;
      entered.current = true;
      const done = () => { if (!current()) return; release(el); el.style.opacity = ''; el.style.transform = ''; el.dataset.panelPhase = 'open'; };
      if (kind === 'expand') {
        const from = reentering ? el.getBoundingClientRect().width : 0;
        release(el); el.style.opacity = ''; el.style.transform = '';
        const target = el.getBoundingClientRect().width;
        if (target < 1) { done(); return; }
        pin(el, target); el.style.width = `${from}px`;
        controls = animate(el, { width: [`${from}px`, `${target}px`] }, { duration: DUR.slow, ease: EASE.brandOut });
      } else {
        release(el); el.style.opacity = '0';
        controls = kind === 'slide'
          ? animate(el, { opacity: [0, 1], x: [ox, 0] }, { duration: dur, ease: EASE.brandOut })
          : animate(el, { opacity: [0, 1] }, { duration: DUR.fast, ease: EASE.standard });
      }
      void Promise.resolve(controls).then(done);
    } else {
      const finish = () => { if (current()) latest.current.safeToRemove?.(); };
      if (kind === 'expand') {
        const from = el.getBoundingClientRect().width;
        pin(el, from); el.style.width = `${from}px`;
        controls = animate(el, { width: '0px' }, { duration: DUR.slow * 0.7, ease: EASE.exit });
      } else {
        controls = kind === 'slide'
          ? animate(el, { opacity: 0, x: ox }, { duration: dur * 0.7, ease: EASE.exit })
          : animate(el, { opacity: 0 }, { duration: DUR.fast * 0.7, ease: EASE.exit });
      }
      void Promise.resolve(controls).then(finish);
    }
    return () => { controls?.stop(); };
  }, [isPresent]);

  return <div ref={ref} className={className} style={FRAME_STYLE}>{children}</div>;
}

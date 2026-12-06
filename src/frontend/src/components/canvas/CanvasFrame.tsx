import type { ReactNode, Ref } from 'react';
import { CanvasTabBar } from './CanvasTabBar';

/**
 * Every canvas tab has the same shell: its tab strip sits on the app frame, level with the
 * conversation title, and its content in the card that the conversation and canvas share.
 */
export function CanvasFrame({ label, className = '', cardRef, tabBar = <CanvasTabBar />, children }: {
  label?: string;
  className?: string;
  cardRef?: Ref<HTMLDivElement>;
  tabBar?: ReactNode;
  children: ReactNode;
}) {
  return <aside className={`jx-canvas ${className}`} aria-label={label}>
    {tabBar}
    <div ref={cardRef} className="jx-canvas-card">{children}</div>
  </aside>;
}

import { memo, useCallback, useEffect, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from 'react';
import { createPortal } from 'react-dom';
import { Popover } from 'antd';
import type { ChatMessage } from '../../types';
import { t } from '../../i18n';
import { reuseConversationTurns, type ConversationTurn } from '../../utils/conversationNavigation';
import { flashElement } from '../../utils/scroll';
import '../../styles/conversationNavigation.css';

export function ConversationNavigation({ messages, chatListRef, hidden = false }: {
  hidden?: boolean; messages: readonly ChatMessage[]; chatListRef: RefObject<HTMLDivElement | null>;
}) {
  const [derived, setDerived] = useState(() => ({ messages, turns: reuseConversationTurns(null, messages) }));
  let turns = derived.turns;
  if (derived.messages !== messages) { turns = reuseConversationTurns(derived.turns, messages); setDerived({ messages, turns }); }
  const anchors = turns.map((turn) => turn.uid).join(',');
  const [activeUid, setActiveUid] = useState<string | null>(null);
  const [previewUid, setPreviewUid] = useState<string | null>(null);
  const [position, setPosition] = useState<{ top: number; left: number; height: number } | null>(null);
  const railRef = useRef<HTMLElement>(null);

  useEffect(() => {
    if (hidden) return;
    const list = chatListRef.current, scroller = list?.closest<HTMLElement>('.jx-chatViewport');
    if (!list || !scroller || !anchors) return;
    const anchorUids = anchors.split(',');
    const elements = anchorUids.map((uid) => list.querySelector<HTMLElement>(`[data-message-uid="${uid}"]`));
    let frame = 0;
    const update = () => {
      frame = 0;
      const rect = scroller.getBoundingClientRect(), height = Math.max(0, rect.height - 32);
      const next = { top: rect.top + 16 + height / 2, left: Math.max(0, rect.left) + 8, height: Math.min(360, height) };
      setPosition((p) => (p?.top === next.top && p.left === next.left && p.height === next.height ? p : next));
      const readingLine = rect.top + Math.min(96, height * 0.25);
      let low = 0, high = elements.length;
      while (low < high) {
        const mid = (low + high) >>> 1;
        if (elements[mid] && elements[mid]!.getBoundingClientRect().top <= readingLine) low = mid + 1; else high = mid;
      }
      const atEnd = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= 8;
      setActiveUid(atEnd ? anchorUids[anchorUids.length - 1] : anchorUids[Math.max(0, low - 1)]);
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    schedule();
    scroller.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    const observer = new ResizeObserver(schedule);
    observer.observe(scroller); observer.observe(list);
    return () => { cancelAnimationFrame(frame); observer.disconnect(); scroller.removeEventListener('scroll', schedule); window.removeEventListener('resize', schedule); };
  }, [anchors, chatListRef, hidden]);

  useEffect(() => {
    const rail = railRef.current;
    if (!rail || rail.matches(':hover') || rail.contains(document.activeElement)) return;
    const btn = rail.querySelector<HTMLElement>('[aria-current="location"]');
    if (!btn) return;
    const br = btn.getBoundingClientRect(), rr = rail.getBoundingClientRect();
    if (br.top < rr.top) rail.scrollTop -= rr.top - br.top;
    else if (br.bottom > rr.bottom) rail.scrollTop += br.bottom - rr.bottom;
  }, [activeUid, anchors]);

  const navigate = useCallback((uid: string) => {
    const list = chatListRef.current, scroller = list?.closest<HTMLElement>('.jx-chatViewport');
    const target = list?.querySelector<HTMLElement>(`[data-message-uid="${uid}"]`);
    if (!target || !scroller) return;
    setPreviewUid(null);
    const top = scroller.scrollTop + target.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 24;
    scroller.scrollTo({ top: Math.max(0, top), behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
    flashElement(target);
  }, [chatListRef]);

  if (hidden || !turns.length || !position || position.height < 44) return null;

  return createPortal(
    <nav ref={railRef} className="jx-conversationNav" aria-label={t('当前会话导航')}
      style={{ top: position.top, left: position.left, maxHeight: position.height }}
      onKeyDown={(e) => {
        if (e.key === 'Escape') { setPreviewUid(null); e.stopPropagation(); return; }
        const buttons = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
        const next = e.key === 'ArrowDown' ? Math.min(index + 1, buttons.length - 1) : e.key === 'ArrowUp' ? Math.max(0, index - 1)
          : e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 : -1;
        if (next >= 0) { e.preventDefault(); buttons[next]?.focus(); }
      }}>
      {turns.map((turn, i) => (
        <ConversationNavItem key={turn.uid} turn={turn} index={i} active={activeUid === turn.uid}
          previewOpen={previewUid === turn.uid} setPreviewUid={setPreviewUid} navigate={navigate} />
      ))}
    </nav>,
    document.body,
  );
}

const ConversationNavItem = memo(function ConversationNavItem({ turn, index, active, previewOpen, setPreviewUid, navigate }: {
  turn: ConversationTurn; index: number; active: boolean; previewOpen: boolean;
  setPreviewUid: Dispatch<SetStateAction<string | null>>; navigate: (uid: string) => void;
}) {
  const title = turn.title || t('第 {n} 轮对话', { n: index + 1 });
  return (
    <Popover placement="right" trigger={['hover', 'focus']} open={previewOpen} arrow={false} mouseEnterDelay={0.12}
      classNames={{ root: 'jx-conversationNav-popover' }}
      onOpenChange={(open) => setPreviewUid((cur) => (open ? turn.uid : cur === turn.uid ? null : cur))}
      content={<div className="jx-conversationNav-preview"><div className="jx-conversationNav-title">{title}</div><div className="jx-conversationNav-summary">{turn.preview || t('暂无回复')}</div></div>}>
      <button type="button" className="jx-conversationNav-button" aria-label={t('跳转到：{title}', { title })} aria-current={active ? 'location' : undefined} onClick={() => navigate(turn.uid)}>
        <span className="jx-conversationNav-mark" aria-hidden="true" />
      </button>
    </Popover>
  );
});

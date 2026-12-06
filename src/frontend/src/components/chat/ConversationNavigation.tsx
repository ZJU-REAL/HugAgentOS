import { memo, useCallback, useEffect, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from 'react';
import { createPortal } from 'react-dom';
import { Popover } from 'antd';
import type { ChatMessage } from '../../types';
import { t } from '../../i18n';
import { reuseConversationTurns, type ConversationTurn } from '../../utils/conversationNavigation';
import { flashElement } from '../../utils/scroll';
import '../../styles/conversationNavigation.css';

interface ConversationNavigationProps {
  hidden?: boolean;
  messages: readonly ChatMessage[];
  chatListRef: RefObject<HTMLDivElement | null>;
}

/** Mounted per chat so preview/focus state cannot leak to another conversation. */
export function ConversationNavigation({ messages, chatListRef, hidden = false }: ConversationNavigationProps) {
  // `messages` changes on every streaming commit; keep the turn array (and each
  // turn object) stable unless a title/preview actually changed, so the memoized
  // rail items below skip re-rendering.
  const [derived, setDerived] = useState(() => ({ messages, turns: reuseConversationTurns(null, messages) }));
  let turns = derived.turns;
  if (derived.messages !== messages) {
    turns = reuseConversationTurns(derived.turns, messages);
    setDerived({ messages, turns });
  }
  const anchors = turns.map((turn) => turn.uid).join(',');
  const [activeUid, setActiveUid] = useState<string | null>(null);
  const [previewUid, setPreviewUid] = useState<string | null>(null);
  const [position, setPosition] = useState<{ top: number; left: number; height: number } | null>(null);
  const railRef = useRef<HTMLElement>(null);

  useEffect(() => {
    if (hidden) return;
    const list = chatListRef.current;
    const scroller = list?.closest<HTMLElement>('.jx-chatViewport');
    if (!list || !scroller || !anchors) return;
    const anchorUids = anchors.split(',');
    const elements = anchorUids.map(uid => list.querySelector<HTMLElement>(`[data-message-uid="${uid}"]`));
    let frame = 0;
    const update = () => {
      frame = 0;
      const rect = scroller.getBoundingClientRect();
      const height = Math.max(0, rect.height - 32);
      const nextPosition = {
        top: rect.top + 16 + height / 2,
        left: Math.max(0, rect.left) + 8,
        height: Math.min(360, height),
      };
      setPosition((previous) => previous?.top === nextPosition.top
        && previous.left === nextPosition.left && previous.height === nextPosition.height
        ? previous : nextPosition);
      // Last question above the reading line owns the following answer, even a very long one.
      const readingLine = rect.top + Math.min(96, height * 0.25);
      let current = anchorUids[0];
      let low = 0, high = elements.length;
      while (low < high) {
        const middle = (low + high) >>> 1;
        const element = elements[middle];
        if (element && element.getBoundingClientRect().top <= readingLine) low = middle + 1;
        else high = middle;
      }
      current = anchorUids[Math.max(0, low - 1)];
      // At the bottom the last turn may be too short to reach the reading line.
      if (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= 8) {
        current = anchorUids[anchorUids.length - 1];
      }
      setActiveUid(current);
    };
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(update);
    };
    schedule();
    scroller.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    const observer = new ResizeObserver(schedule);
    observer.observe(scroller);
    observer.observe(list);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      scroller.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
    };
  }, [anchors, chatListRef, hidden]);

  useEffect(() => {
    const rail = railRef.current;
    if (!rail || rail.matches(':hover') || rail.contains(document.activeElement)) return;
    const button = rail.querySelector<HTMLElement>('[aria-current="location"]');
    if (!button) return;
    const buttonRect = button.getBoundingClientRect();
    const railRect = rail.getBoundingClientRect();
    if (buttonRect.top < railRect.top) rail.scrollTop -= railRect.top - buttonRect.top;
    else if (buttonRect.bottom > railRect.bottom) rail.scrollTop += buttonRect.bottom - railRect.bottom;
  }, [activeUid, anchors]);

  const navigate = useCallback((uid: string) => {
    const list = chatListRef.current;
    const scroller = list?.closest<HTMLElement>('.jx-chatViewport');
    const target = list?.querySelector<HTMLElement>(`[data-message-uid="${uid}"]`);
    if (!target || !scroller) return;
    setPreviewUid(null);
    const top = scroller.scrollTop + target.getBoundingClientRect().top
      - scroller.getBoundingClientRect().top - 24;
    scroller.scrollTo({
      top: Math.max(0, top),
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
    });
    flashElement(target);
  }, [chatListRef]);

  if (hidden || !turns.length || !position || position.height < 44) return null;

  return createPortal(
    <nav
      ref={railRef}
      className="jx-conversationNav"
      aria-label={t('当前会话导航')}
      style={{ top: position.top, left: position.left, maxHeight: position.height }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          setPreviewUid(null);
          event.stopPropagation();
          return;
        }
        const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
        const next = event.key === 'ArrowDown' ? Math.min(index + 1, buttons.length - 1)
          : event.key === 'ArrowUp' ? Math.max(0, index - 1)
            : event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : -1;
        if (next >= 0) {
          event.preventDefault();
          buttons[next]?.focus();
        }
      }}
    >
      {turns.map((turn, index) => (
        <ConversationNavItem
          key={turn.uid}
          turn={turn}
          index={index}
          active={activeUid === turn.uid}
          previewOpen={previewUid === turn.uid}
          setPreviewUid={setPreviewUid}
          navigate={navigate}
        />
      ))}
    </nav>,
    document.body,
  );
}

interface ConversationNavItemProps {
  turn: ConversationTurn;
  index: number;
  active: boolean;
  previewOpen: boolean;
  setPreviewUid: Dispatch<SetStateAction<string | null>>;
  navigate: (uid: string) => void;
}

/** Memoized so a scroll step or streaming commit re-renders only the items whose state changed. */
const ConversationNavItem = memo(function ConversationNavItem({
  turn, index, active, previewOpen, setPreviewUid, navigate,
}: ConversationNavItemProps) {
  const title = turn.title || t('第 {n} 轮对话', { n: index + 1 });
  return (
    <Popover
      placement="right"
      trigger={['hover', 'focus']}
      open={previewOpen}
      onOpenChange={(open) => setPreviewUid((current) => open ? turn.uid : current === turn.uid ? null : current)}
      arrow={false}
      mouseEnterDelay={0.12}
      classNames={{ root: 'jx-conversationNav-popover' }}
      content={(
        <div className="jx-conversationNav-preview">
          <div className="jx-conversationNav-title">{title}</div>
          <div className="jx-conversationNav-summary">
            {turn.preview || t('暂无回复')}
          </div>
        </div>
      )}
    >
      <button
        type="button"
        className="jx-conversationNav-button"
        aria-label={t('跳转到：{title}', { title })}
        aria-current={active ? 'location' : undefined}
        onClick={() => navigate(turn.uid)}
      >
        <span className="jx-conversationNav-mark" aria-hidden="true" />
      </button>
    </Popover>
  );
});

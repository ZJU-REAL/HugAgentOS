import { useEffect, useRef, type ReactNode, useState, useLayoutEffect, type RefObject } from 'react';
import { Button, Dropdown, Input } from 'antd';
import { ChevronDown, Columns2, Maximize2, Minimize2, PanelRight, Plus, X, Search } from 'lucide-react';
import { motion, useReducedMotion } from 'motion/react';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { SPRING } from '../../utils/motionTokens';
import { t } from '../../i18n';
import type { CanvasTab } from '../../stores/canvasStore';
import { IconButton } from '../ui';
import { tabKindLabel, tabIcon, tabLabel, tabTitle } from './canvasTabPresentation';
import { useCanvasTabs } from './useCanvasTabs';
import './CanvasTabBar.css';

type Tabs = ReturnType<typeof useCanvasTabs>;

export function CanvasTabBar({ controlsOnly = false, onWidthChange, actions }: {
  /** The embedded module draws its own tabs; only the panel controls float over it. */
  controlsOnly?: boolean;
  onWidthChange?: (width: number) => void;
  /** Actions of the tab on screen, before the panel's own. */
  actions?: ReactNode;
} = {}) {
  const state = useCanvasTabs();
  const isMobile = useIsMobileViewport();
  const barRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!controlsOnly || !barRef.current || !onWidthChange) return;
    const element = barRef.current;
    const observer = new ResizeObserver(() => onWidthChange(element.getBoundingClientRect().width));
    observer.observe(element);
    return () => observer.disconnect();
  }, [controlsOnly, onWidthChange]);

  return <div ref={barRef} className={`jx-canvasTabs${controlsOnly ? ' jx-canvasTabs--controls' : ''}`}>
    {!controlsOnly && (isMobile ? <MobileTitle state={state} /> : <TabStrip state={state} />)}
    <PanelActions state={state} isMobile={isMobile}>
      {!state.launcherOpen && actions}
      {controlsOnly && state.tabs.length > 1 && <CanvasTabMenu tabs={state.tabs} onActivate={state.activate} onClose={state.close} onCloseAll={state.closeAll}>
        <Button type="text" shape="circle" className="jx-iconBtn" aria-label={t('全部标签')} icon={<ChevronDown />} />
      </CanvasTabMenu>}
    </PanelActions>
  </div>;
}

/** Phones: the canvas covers the conversation, so one title opens the list of tabs. */
function MobileTitle({ state }: { state: Tabs }) {
  const active = state.tabs.find(tab => tab.id === state.activeTabId);
  return <CanvasTabMenu tabs={state.tabs} onActivate={state.activate} onClose={state.close} onCloseAll={state.closeAll}>
    <Button type="text" className="jx-canvasTabs-title">
      <span>{state.launcherOpen || !active ? t('新标签页') : tabLabel(active)}</span><ChevronDown />
    </Button>
  </CanvasTabMenu>;
}

function TabStrip({ state }: { state: Tabs }) {
  const { tabs, launcherOpen } = state;
  const listRef = useRef<HTMLDivElement>(null);
  const activeIndex = launcherOpen ? tabs.length : tabs.findIndex(tab => tab.id === state.activeTabId);
  const labels = tabs.map(tab => tabLabel(tab) + (tab.kind === 'file' && tab.dirty ? '*' : '')).join('\n');
  const hidden = useTabOverflow(listRef, activeIndex, `${labels}|${launcherOpen}`);
  const hiddenTabs = tabs.filter((_, index) => hidden.has(index));
  return <>
    <div ref={listRef} className="jx-canvasTabs-list" role="tablist" aria-label={t('右侧面板')}>
      {tabs.map((tab, index) => <TabContextMenu key={tab.id} tab={tab} state={state}>
        <Tab title={tabTitle(tab)} label={tabLabel(tab)} icon={tabIcon(tab)} pane={state.pane}
          active={index === activeIndex} hidden={hidden.has(index)} dirty={tab.kind === 'file' && tab.dirty}
          onActivate={() => state.activate(tab.id)} onClose={() => state.close(tab.id)} />
      </TabContextMenu>)}
      {launcherOpen && <Tab title={t('新标签页')} label={t('新标签页')} icon={<Plus />} pane={state.pane} active onClose={state.closeLauncher} />}
    </div>
    {hiddenTabs.length > 0 && <CanvasTabMenu tabs={hiddenTabs} onActivate={state.activate} onClose={state.close} onCloseAll={state.closeAll}>
      <Button type="text" size="small" className="jx-canvasTabs-more">{t('还有 {n} 个', { n: hiddenTabs.length })}<ChevronDown /></Button>
    </CanvasTabMenu>}
    <IconButton label={t('新建标签页')} icon={<Plus />} className="jx-canvasTabs-add" onClick={state.openLauncher} />
  </>;
}

function TabContextMenu({ tab, state, children }: { tab: CanvasTab; state: Tabs; children: ReactNode }) {
  return <Dropdown trigger={['contextMenu']} menu={{ items: [
    { key: 'move', icon: <Columns2 />, label: state.pane === 'secondary' ? t('移到左边') : t('移到右边'), onClick: () => state.move(tab.id) },
    ...(state.tabs.length > 1 ? [{ key: 'others', label: t('关闭其他'), onClick: () => state.closeOthers(tab.id) }] : []),
    { key: 'close', label: t('关闭'), onClick: () => state.close(tab.id) },
  ] }}>{children}</Dropdown>;
}

interface TabProps {
  title: string;
  label: string;
  icon: ReactNode;
  pane: string;
  active: boolean;
  hidden?: boolean;
  dirty?: boolean;
  onActivate?: () => void;
  onClose: () => void;
}

function Tab({ title, label, icon, pane, active, hidden, dirty, onActivate, onClose, ...menuProps }: TabProps) {
  const reducedMotion = useReducedMotion();
  return <div {...menuProps} className={`jx-canvasTab${active ? ' is-active' : ''}${hidden ? ' is-hidden' : ''}`}
    role="tab" aria-selected={active} tabIndex={0} title={title} onClick={onActivate}
    onAuxClick={event => { if (event.button === 1) { event.preventDefault(); onClose(); } }}
    onKeyDown={event => {
      if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return;
      event.preventDefault();
      onActivate?.();
    }}>
    {/* One shared pill per pane: switching tabs slides it across. */}
    {active && <motion.span className="jx-canvasTab-ink" layoutId={`canvasTabInk:${pane}`} aria-hidden transition={reducedMotion ? { duration: 0 } : SPRING.ink} />}
    <span className="jx-canvasTab-icon" aria-hidden>{icon}</span>
    <span className="jx-canvasTab-title">{label}</span>
    {dirty && <span className="jx-canvasTab-dot" role="img" aria-label={t('有未保存的修改')} />}
    <button type="button" className="jx-canvasTab-close" aria-label={t('关闭「{name}」', { name: title })}
      onClick={event => { event.stopPropagation(); onClose(); }}><X /></button>
  </div>;
}

/** Split, fullscreen and collapse belong to the panel, so a split panel shows them once, on the right. */
function PanelActions({ state, isMobile, children }: { state: Tabs; isMobile: boolean; children?: ReactNode }) {
  if (state.isSplit && state.pane === 'primary') return children ? <div className="jx-canvasTabs-actions">{children}</div> : null;
  return <div className="jx-canvasTabs-actions">
    {children}
    {(!isMobile || state.isSplit) && <IconButton label={state.isSplit ? t('合并分屏') : t('分屏')} icon={<Columns2 />} active={state.isSplit} onClick={state.toggleSplit} />}
    {!isMobile && <IconButton label={state.isFullscreen ? t('退出全屏') : t('全屏')} icon={state.isFullscreen ? <Minimize2 /> : <Maximize2 />} onClick={state.toggleFullscreen} />}
    <IconButton label={isMobile ? t('返回对话') : t('收起右侧面板')} icon={isMobile ? <X /> : <PanelRight />}
      className={isMobile ? '' : 'is-on'} onClick={state.collapse} />
  </div>;
}

interface CanvasTabMenuProps {
  tabs: CanvasTab[];
  onActivate: (id: string) => void;
  onClose: (id: string) => void;
  onCloseAll: () => void;
  children: ReactNode;
}

/** Menu of the tabs that do not fit on the strip. Search appears once the list is long. */
function CanvasTabMenu({ tabs, onActivate, onClose, onCloseAll, children }: CanvasTabMenuProps) {
  const [keyword, setKeyword] = useState('');
  const matched = tabs.filter(tab => tabTitle(tab).toLowerCase().includes(keyword.trim().toLowerCase()));
  return <Dropdown trigger={['click']} classNames={{ root: 'jx-canvasTabMenu' }}
    onOpenChange={open => { if (!open) setKeyword(''); }}
    menu={{
      onClick: ({ key }) => { if (key === 'close-all') onCloseAll(); else if (key !== 'find') onActivate(key); },
      items: [
        ...(tabs.length > 2 ? [{
          key: 'find', disabled: true,
          label: <Input variant="borderless" prefix={<Search />} placeholder={t('搜索标签')} aria-label={t('搜索标签')} value={keyword}
            onChange={event => setKeyword(event.target.value)} onKeyDown={event => event.stopPropagation()} />,
        }, { key: 'find-line', type: 'divider' as const }] : []),
        ...matched.map(tab => ({
          key: tab.id, icon: tabIcon(tab),
          label: <span className="jx-canvasTabMenu-row">
            <span className="jx-canvasTabMenu-name" title={tabTitle(tab)}>{tabLabel(tab)}</span>
            <small>{tabKindLabel(tab)}</small>
            <button type="button" className="jx-canvasTabMenu-close" aria-label={t('关闭「{name}」', { name: tabTitle(tab) })}
              onClick={event => { event.stopPropagation(); onClose(tab.id); }}><X /></button>
          </span>,
        })),
        { key: 'line', type: 'divider' as const },
        { key: 'close-all', label: t('全部关闭') },
      ],
    }}>
    {children}
  </Dropdown>;
}

const RESERVED = 140;

/**
 * How many tabs fit in the strip, in order. The active tab always counts, so a tab opened
 * last never hides behind the menu. `key` must change with anything that changes widths.
 */
function useTabOverflow(listRef: RefObject<HTMLElement | null>, activeIndex: number, key: string): ReadonlySet<number> {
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

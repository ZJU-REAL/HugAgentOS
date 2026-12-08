import { useLayoutEffect, useRef, useState } from 'react';
import { useLocation, useNavigationType } from 'react-router';
import { ArrowLeft, ArrowRight, PanelLeft, Search } from 'lucide-react';
import { usePageConfig } from '../../../hooks/usePageConfig';
import { t } from '../../../i18n';
import { useHybridDualMode } from '../../../stores/deploymentModeStore';
import { useUIStore } from '../../../stores/uiStore';
import { IconButton } from '../../ui';
import { LocationFilterButton } from './LocationFilterButton';
import type { DesktopPlatform } from './platform';
import './titlebar.css';

/**
 * The left half of the desktop title row: room for the traffic lights (macOS) or the product logo
 * (Windows/Linux), then sidebar, back, forward, the location filter (local + cloud mode only) and search. The conversation title and its tools
 * continue the same row from WorkspaceHeader, aligned with the content card.
 */
export function DesktopTitlebar({ platform, canCollapse }: { platform: DesktopPlatform; canCollapse: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const collapsed = useUIStore(s => s.siderCollapsed);
  const setCollapsed = useUIStore(s => s.setSiderCollapsed);
  const openSearch = useUIStore(s => s.openSearchModal);
  const logo = usePageConfig('branding.logo_url', '/home/logo.svg');
  const { back, forward } = useHistoryEdges();
  const dual = useHybridDualMode();

  useLayoutEffect(() => {
    const root = document.documentElement;
    // Tells the shell the app draws this row (its own drag strip steps aside) and moves the sidebar below it.
    root.dataset.desktopTitlebar = 'app';
    // When the sidebar is narrower than these buttons, the header title starts after them instead.
    const main = document.querySelector('.jx-appMainLayout');
    const sync = () => {
      const bar = ref.current;
      if (!bar || !main) return;
      const inset = Math.max(0, Math.round(bar.getBoundingClientRect().right - main.getBoundingClientRect().left));
      root.style.setProperty('--jx-desktop-titlebar-inset', `${inset}px`);
    };
    const observer = new ResizeObserver(sync);
    if (main) observer.observe(main);
    sync();
    return () => {
      observer.disconnect();
      delete root.dataset.desktopTitlebar;
      root.style.removeProperty('--jx-desktop-titlebar-inset');
    };
  }, []);

  return <div ref={ref} className="jx-desktopTitlebar">
    {platform === 'macos' ? <span className="jx-desktopTitlebarLights" /> : <img className="jx-desktopTitlebarLogo" src={logo} alt="" />}
    <IconButton label={collapsed ? t('展开侧边栏') : t('收起侧边栏')} icon={<PanelLeft />} disabled={!canCollapse} onClick={() => setCollapsed(!collapsed)} />
    <span className="jx-desktopTitlebarGap" />
    <IconButton label={t('后退')} icon={<ArrowLeft />} disabled={!back} onClick={() => window.history.back()} />
    <IconButton label={t('前进')} icon={<ArrowRight />} disabled={!forward} onClick={() => window.history.forward()} />
    {dual && <LocationFilterButton />}
    <IconButton label={t('搜索对话')} icon={<Search />} onClick={openSearch} />
  </div>;
}

/** The router numbers its own history entries (history.state.idx, 0 = where the app was entered), so Back stops
 *  before the shell's pages and Forward lights only after going back. A new navigation drops the forward entries. */
function useHistoryEdges() {
  const { key } = useLocation();
  const type = useNavigationType();
  const index = (window.history.state as { idx?: number } | null)?.idx ?? 0;
  const [seen, setSeen] = useState({ key, last: index });
  if (seen.key !== key) setSeen({ key, last: type === 'PUSH' ? index : Math.max(seen.last, index) });
  return { back: index > 0, forward: index < seen.last };
}

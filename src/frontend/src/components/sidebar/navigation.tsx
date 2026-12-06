import { useId, useState, type ReactNode } from 'react';
import { Tooltip } from 'antd';
import { ChevronRight, PanelLeft, Search, X } from 'lucide-react';
import { t } from '../../i18n';
import { useUIStore } from '../../stores/uiStore';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';

interface NavItemProps {
  label: string;
  icon?: ReactNode;
  active?: boolean;
  /** Second-level rows leave the icon column empty so every label shares one left edge. */
  sub?: boolean;
  /** Unread count or other short status at the end of the row. */
  end?: ReactNode;
  onClick: () => void;
}

export function NavItem({ label, icon, active, sub, end, onClick }: NavItemProps) {
  return <button type="button" className={`jx-navItem${sub ? ' jx-navItem--sub' : ''}${active ? ' active' : ''}`}
    aria-current={active ? 'page' : undefined} onClick={onClick}>
    {icon}
    <span className="jx-navItemLabel" title={label}>{label}</span>
    {end}
  </button>;
}

/** A module whose second-level pages unfold below it. Opening a folded group also enters it. */
export function NavGroup({ label, icon, active, onOpen, children }: {
  label: string; icon: ReactNode; active: boolean; onOpen: () => void; children: ReactNode;
}) {
  const mobile = useIsMobileViewport();
  const [collapsed, setCollapsed] = useState(mobile && !active);
  const id = useId();
  return <div className="jx-navGroup">
    {/* The parent is marked only while folded; unfolded, the selected child carries the mark. */}
    <button type="button" className={`jx-navItem${active && collapsed ? ' active' : ''}`} aria-expanded={!collapsed} aria-controls={id}
      onClick={() => { setCollapsed(!collapsed); if (collapsed) onOpen(); }}>
      {icon}
      <span className="jx-navItemLabel">{label}</span>
      {mobile && collapsed && <ChevronRight aria-hidden="true" />}
    </button>
    <div id={id} className={`jx-expandWrap${collapsed ? '' : ' jx-expandWrap--open'}`}><div className="jx-navGroupItems">{children}</div></div>
  </div>;
}

interface RailButtonProps {
  label: string; icon: ReactNode; active?: boolean; unread?: boolean; onClick: () => void;
}

/** Icon-only entry used by the module rail and by the collapsed classic sidebar. */
export function RailButton({ label, icon, active, unread, onClick }: RailButtonProps) {
  return <Tooltip title={label} placement="right">
    <button type="button" className={`jx-moduleButton${active ? ' active' : ''}`} aria-label={label}
      aria-current={active ? 'page' : undefined} onClick={onClick}>
      {icon}{unread && <i className="jx-navDot" />}
      <span className="jx-moduleButtonLabel" aria-hidden="true">{label}</span>
    </button>
  </Tooltip>;
}

/** Search and collapse belong to the sidebar as a whole; the second classic column only collapses.
 *  On desktop both live in the title row, so the header keeps only the module name. */
export function SidebarHeader({ title, search = true, collapseLabel = t('收起侧边栏'), onCollapse }: {
  title: ReactNode; search?: boolean; collapseLabel?: string; onCollapse?: () => void;
}) {
  const openSearch = useUIStore(s => s.openSearchModal);
  const mobile = useIsMobileViewport();
  return <header className="jx-moduleSidebarHeader">
    {title}
    {search && <button type="button" className="jx-sideAction" aria-label={t('搜索对话')} onClick={openSearch}><Search /></button>}
    {onCollapse && <button type="button" className="jx-sideAction" aria-label={collapseLabel} onClick={onCollapse}>{mobile ? <X /> : <PanelLeft />}</button>}
  </header>;
}

import { useRef, useState } from 'react';
import { Dropdown } from 'antd';
import { Ellipsis } from 'lucide-react';
import type { PanelKey } from '../../types';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { t } from '../../i18n';
import type { ModuleEntry } from './moduleNavigation';
import type { SidebarProps } from './sidebarTypes';
import { useModuleBadges } from './useModuleBadges';

export function MoreModules({ entries, panel, onSelect, expanded = false }: {
  entries: readonly ModuleEntry[]; panel: PanelKey; onSelect: SidebarProps['onSetPanel']; expanded?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const badges = useModuleBadges();
  const mobile = useIsMobileViewport();
  const unread = entries.reduce((sum, { id }) => sum + (badges[id] ?? 0), 0);
  if (!entries.length) return null;
  const active = entries.some(entry => entry.meta.targetPanel === panel);
  return <Dropdown open={open} onOpenChange={visible => {
    setOpen(visible);
    if (!visible) requestAnimationFrame(() => trigger.current?.focus());
  }} classNames={{ root: 'jx-moreModulesMenu' }} autoFocus trigger={['click']} placement="bottomLeft"
    // Beside the rail there is room to the right; inside a column the menu drops below its row.
    align={expanded || mobile ? undefined : { points: ['tl', 'tr'], offset: [6, 0] }}
    popupRender={menu => <div onKeyDownCapture={event => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation(); setOpen(false); trigger.current?.focus();
      }
    }}>{menu}</div>}
    menu={{ selectable: true, selectedKeys: [panel], items: entries.map(({ id, meta }) => ({
      key: id, label: meta.label, icon: <meta.icon />, extra: badges[id] || undefined,
      onClick: () => { setOpen(false); onSelect(meta.targetPanel); },
    })) }}>
    <button ref={trigger} type="button" className={`${expanded ? 'jx-navItem' : 'jx-moduleButton'}${active ? ' active' : ''}`}
      aria-label={t('更多')} aria-haspopup="menu" aria-expanded={open} onKeyDown={event => {
        if (['Enter', ' ', 'ArrowDown'].includes(event.key)) {
          event.preventDefault(); event.stopPropagation(); setOpen(true);
        }
      }}>
      <Ellipsis aria-hidden="true" />
      <span className={expanded ? 'jx-navItemLabel' : 'jx-moduleButtonLabel'}>{t('更多')}</span>
      {unread > 0 && (expanded ? <span className="jx-navCount">{unread}</span> : <i className="jx-navDot" />)}
    </button>
  </Dropdown>;
}

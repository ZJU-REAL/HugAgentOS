import { useState, type ReactNode } from 'react';
import { Dropdown, Input } from 'antd';
import { Search, X } from 'lucide-react';
import type { CanvasTab } from '../../stores/canvasStore';
import { t } from '../../i18n';
import { tabIcon, tabKindLabel, tabLabel, tabTitle } from './canvasTabPresentation';

interface CanvasTabMenuProps {
  tabs: CanvasTab[];
  onActivate: (id: string) => void;
  onClose: (id: string) => void;
  onCloseAll: () => void;
  children: ReactNode;
}

/** Menu of the tabs that do not fit on the strip. Search appears once the list is long. */
export function CanvasTabMenu({ tabs, onActivate, onClose, onCloseAll, children }: CanvasTabMenuProps) {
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

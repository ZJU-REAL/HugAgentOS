import { useState, type ReactNode } from 'react';
import { Dropdown } from 'antd';
import { Cloud, Funnel, MessagesSquare } from 'lucide-react';
import { ThisComputerIcon } from '../hybrid/ThisComputerIcon';
import { t } from '../../../i18n';
import { useSidebarLocationFilterStore, type SidebarLocationFilter } from '../../../stores/sidebarLocationFilterStore';
import { IconButton } from '../../ui';

/** Title-bar funnel (local + cloud mode only): lists all conversations, only this machine's, or only the cloud's. */
export function LocationFilterButton() {
  const filter = useSidebarLocationFilterStore(s => s.filter);
  const setFilter = useSidebarLocationFilterStore(s => s.setFilter);
  const [open, setOpen] = useState(false);
  // The selected item gets its check mark from the shared dropdown style (antd.css).
  const options: { key: SidebarLocationFilter; label: string; icon: ReactNode }[] = [
    { key: 'all', label: t('全部对话'), icon: <MessagesSquare /> },
    { key: 'local', label: t('本机对话'), icon: <ThisComputerIcon /> },
    { key: 'cloud', label: t('云端对话'), icon: <Cloud /> },
  ];
  const current = options.find(option => option.key === filter)?.label ?? '';
  return <Dropdown trigger={['click']} placement="bottomLeft" open={open} onOpenChange={setOpen} classNames={{ root: 'jx-rowMenu jx-locationFilterMenu' }}
    menu={{ items: options, selectable: true, selectedKeys: [filter], onClick: ({ key }) => setFilter(key as SidebarLocationFilter) }}>
    <IconButton label={filter === 'all' ? t('筛选对话') : t('筛选对话：{name}', { name: current })} icon={<Funnel />}
      active={filter !== 'all'} className={open ? 'is-on' : ''} aria-haspopup="menu" aria-expanded={open} />
  </Dropdown>;
}

import { useState } from 'react';
import { Button, type MenuProps } from 'antd';
import { Plus } from 'lucide-react';
import { t } from '../../i18n';
import type { KBItem } from '../../types';
import { Blank, IconButton, List, ListSkeleton, MoreMenu, Page, Row, SearchAction, Section } from '../ui';

interface KbLibrariesProps {
  items: KBItem[];
  loading: boolean;
  isPrivate: boolean;
  selected?: string;
  /** 没有权限新建就不给 */
  onCreate?: () => void;
  onSelect: (id: string) => void;
  menu: (item: KBItem) => MenuProps['items'];
}

export function KbLibraries({ items, loading, isPrivate, selected, onCreate, onSelect, menu }: KbLibrariesProps) {
  const [query, setQuery] = useState('');
  const shown = items.filter(item => `${item.name} ${item.desc}`.toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned) || a.name.localeCompare(b.name, 'zh-CN'));
  const row = (item: KBItem) => <Row key={item.id} title={<span title={item.name}>{item.name}</span>} muted={!item.enabled} selected={item.id === selected} end={item.document_count ?? ''}
    onClick={() => onSelect(item.id)} actions={<MoreMenu items={menu(item)} />} />;
  const off = shown.filter(item => !item.enabled);
  return <Page className="jx-spacePage" title={isPrivate ? t('私有知识库') : t('公共知识库')} actions={<>
    {items.length > 0 && <SearchAction value={query} onChange={setQuery} placeholder={t('搜索知识库')} />}
    {onCreate && items.length > 0 && <IconButton label={t('新建知识库')} icon={<Plus />} onClick={onCreate} />}
  </>}>
    {loading && !items.length ? <ListSkeleton boxed />
      : !items.length ? <Blank inline title={isPrivate ? t('暂无知识库') : t('暂无公共知识库')}
        action={onCreate && <Button size="small" icon={<Plus />} onClick={onCreate}>{t('新建知识库')}</Button>} />
      : !shown.length ? <Blank inline title={t('未找到“{name}”', { name: query.trim() })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} /> : null}
    {shown.length > off.length && <List boxed>{shown.filter(item => item.enabled).map(row)}</List>}
    {off.length > 0 && <Section title={t('已停用')}><List boxed>{off.map(row)}</List></Section>}
  </Page>;
}

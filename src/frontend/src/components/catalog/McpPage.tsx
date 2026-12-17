import { useState } from 'react';
import { Button, Dropdown, Segmented, message, type MenuProps } from 'antd';
import { CloudUpload, Link, Plus, Power, Store, Trash2 } from 'lucide-react';
import { deleteMyMcpServer, getMyMcpMarketSubmissions, submitMcpToMarketplace, withdrawMcpMarketSubmission } from '../../api';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { useAuthStore, useCatalogStore } from '../../stores';
import type { MCPItem, McpMarketSubmission } from '../../types';
import { sortCapabilitiesByCreation } from '../../utils/capabilityOrder';
import { stripMarkdown } from '../../utils/markdown';
import { confirmDanger } from '../ui';
import { CapabilityChanges } from './CapabilityChanges';
import { CapabilityComposer } from './CapabilityComposer';
import { CapabilityLibrary, LibraryDetail, LibraryFacts, LibraryProse, useLibrarySelection, useMarketGroups, type LibraryGroup, type LibraryRow } from './library';
import { LibraryEmpty } from './LibraryEmpty';
import { ListingCard } from './ListingCard';
import { McpEditor } from './McpEditor';
import { McpIcon } from './McpIcon';
import { useDeviceCapability } from './useDeviceCapability';
import { useLibraryPage, type LibraryTab } from './useLibraryPage';
import { useListings } from './useListings';
import { searchGroups } from './library/selection';
import { useMcpMarket } from './useMcpMarket';
import { ABILITY_TAB_TITLE } from '../../constants/catalog';

const NEW = '__new__';
const MARKET_CATEGORIES = ['信息检索', '数据分析', '内容创作', '办公协作', '研发工具', '业务系统', '自动化', '通用工具'];
const listingTarget = (listing: McpMarketSubmission) => listing.source_server_id;

export function McpPage() {
  const { catalog, catalogLoading, fetchCatalog, toggleItem } = useCatalogStore();
  const { title } = usePanelHeader('mcp', { title: t(ABILITY_TAB_TITLE.mcp) });
  const canAdd = useAuthStore(state => state.authUser?.can_add_mcp === true);
  const canInstall = useAuthStore(state => state.authUser?.can_install_market_mcp === true);
  const device = useDeviceCapability('mcp');
  const { tab, setTab, query, setQuery } = useLibraryPage();
  // 正在做的事：添加、申请上架、提交本机修改。换一项就结束
  const [task, setTask] = useState<{ id: string; kind: 'add' | 'apply' | 'changes' } | null>(null);
  const listings = useListings({ enabled: canAdd, load: getMyMcpMarketSubmissions, withdraw: withdrawMcpMarketSubmission, targetOf: listingTarget });

  const begin = (id: string, kind: NonNullable<typeof task>['kind']) => { selection.select(id); setTask({ id, kind }); };
  const remove = (item: MCPItem) => confirmDanger({
    title: t('删除“{name}”？', { name: item.name }), content: t('用它的智能体就连不上了。'),
    onOk: async () => {
      try { await deleteMyMcpServer(item.id); selection.close(); await fetchCatalog(); }
      catch (error) { message.error((error as Error).message || t('删除失败')); }
    },
  });
  const toggle = (item: MCPItem) => void toggleItem('mcp', item.id, !item.enabled).catch((error: Error) => message.error(error.message || t('操作失败')));
  const menuOf = (item: MCPItem): MenuProps['items'] => {
    const mine = item.owner === 'self';
    return [
      device(item.id).installId && { key: 'changes', icon: <CloudUpload />, label: t('提交到云端'), onClick: () => begin(item.id, 'changes') },
      mine && !item.marketplace_installed && listings.menuItem(item.id, item.name, () => begin(item.id, 'apply')),
      { key: 'power', icon: <Power />, label: item.enabled ? t('停用') : t('启用'), onClick: () => toggle(item) },
      ...(mine ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => remove(item) }] : []),
    ].filter(Boolean) as MenuProps['items'];
  };
  const rowOf = (item: MCPItem): LibraryRow => {
    const { note, installId } = device(item.id);
    return {
      id: item.id, name: item.name, icon: <McpIcon id={item.id} icon={item.icon} name={item.name} />, menu: menuOf(item), note: item.superseded_by_system ? t('系统已提供') : note, ...listings.rowState(item.id),
      action: installId ? <Button size="small" onClick={() => begin(item.id, 'changes')}>{t('提交')}</Button> : undefined,
    };
  };

  const items = sortCapabilitiesByCreation(catalog.mcp);
  const needle = query.trim().toLowerCase();
  const matched = items.filter(item => !needle || `${item.id} ${item.name} ${item.desc} ${(item.tags || []).join(' ')}`.toLowerCase().includes(needle));
  const rejected = (item: MCPItem) => listings.of(item.id)?.status === 'rejected';
  const on = matched.filter(item => item.enabled && !rejected(item));
  const groups: LibraryGroup[] = [
    { key: 'todo', title: t('待处理'), rows: matched.filter(rejected).map(rowOf) },
    { key: 'mine', title: t('我的'), rows: [...(task?.id === NEW ? [{ id: NEW, name: t('新连接器'), icon: <McpIcon id={NEW} />, note: t('保存失败') }] : []), ...on.filter(item => item.owner === 'self').map(rowOf)] },
    { key: 'org', title: t('组织'), rows: on.filter(item => item.owner !== 'self').map(rowOf) },
    { key: 'off', title: t('停用'), folded: !needle, rows: matched.filter(item => !item.enabled && !rejected(item)).map(rowOf) },
  ];

  const market = useMcpMarket({
    active: canInstall && (tab === 'market' || !!needle), canInstall, onInstalled: () => void fetchCatalog(),
    open: entry => {
      const installed = items.find(item => item.name === entry.display_name);
      return installed && (() => { setTab('installed'); setQuery(''); selection.select(installed.id); });
    },
  });
  const { groups: marketGroups, filter } = useMarketGroups(market, query);
  const inMarket = tab === 'market';
  const shown = inMarket ? marketGroups : searchGroups(groups, marketGroups, needle);
  const selection = useLibrarySelection(shown);
  if (task && task.id !== selection.id) setTask(null);
  const selected = items.find(item => item.id === selection.id);
  const doing = task && task.id === selection.id ? task.kind : undefined;
  const listing = selected && listings.of(selected.id);

  const add = () => { setTab('installed'); setQuery(''); begin(NEW, 'add'); };
  const addMenu: MenuProps['items'] = [
    ...(canAdd ? [{ key: 'url', icon: <Link />, label: t('通过地址添加'), onClick: add }] : []),
    ...(canInstall ? [{ key: 'market', icon: <Store />, label: t('从市场安装'), onClick: () => setTab('market') }] : []),
  ];

  return <CapabilityLibrary title={title} groups={shown} selection={selection} loading={inMarket ? market.loading : catalogLoading} error={inMarket ? market.error : null} onRetry={() => void market.reload()}
    search={{ value: query, onChange: setQuery }}
    tabs={canInstall && <Segmented<LibraryTab> value={tab} onChange={next => { setTab(next); selection.close(); }} options={[{ value: 'installed', label: t('已安装') }, { value: 'market', label: t('市场') }]} />}
    filter={inMarket && filter}
    actions={addMenu.length > 0 && <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: addMenu }}><Button size="small" icon={<Plus />}>{t('添加')}</Button></Dropdown>}
    empty={<LibraryEmpty query={query} title={t('暂无连接器')} onMarket={canInstall && !inMarket ? () => setTab('market') : undefined} onCreate={canAdd ? add : undefined} createText={t('通过地址添加')} />}>
    {selection.id === NEW ? <McpEditor onClose={() => { setTask(null); selection.close(); }} onAdded={id => { setTask(null); void fetchCatalog().then(() => { if (id) selection.select(id); else selection.close(); }); }} />
      : inMarket || !selected ? selection.id && market.detail(selection.id.replace(/^market:/, ''))
        : doing === 'changes' ? <CapabilityChanges key={selected.id} name={selected.name} installId={device(selected.id).installId ?? ''} onClose={() => setTask(null)} />
          : <LibraryDetail key={selected.id} icon={<McpIcon id={selected.id} icon={selected.icon} name={selected.name} size={24} />} title={selected.name} menu={menuOf(selected)}
            footer={selected.enabled && <CapabilityComposer key={selected.id} placeholder={t('输入问题，使用“{name}”', { name: selected.name })} use={{ activeConnector: { id: selected.id, name: selected.name } }} />}>
            {doing === 'apply' ? <ListingCard versioned title={t('上架后全组织都能装，不带你的密钥')} categories={MARKET_CATEGORIES} rejected={listing?.status === 'rejected' ? listing.review_note : undefined} onClose={() => setTask(null)}
              onSubmit={async values => { await submitMcpToMarketplace({ source_server_id: selected.id, ...values }); await listings.reload(); }} />
              : listings.rejection(selected.id, undefined, () => begin(selected.id, 'apply'))}
            {selected.superseded_by_system && <div>{t('系统已经提供了它，对话里用的是系统的。你自己装的这份可以删掉。')}</div>}
            {selected.detail ? <LibraryProse markdown={selected.detail} /> : <div>{stripMarkdown(selected.desc)}</div>}
            <LibraryFacts items={[
              { label: t('标签'), value: selected.tags?.join(t('、')) }, { label: t('来源'), value: device(selected.id).source }, { label: t('版本'), value: selected.version && `v${selected.version.replace(/^v/i, '')}` },
            ]} />
          </LibraryDetail>}
  </CapabilityLibrary>;
}

import { useEffect, useRef, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { Button, Dropdown, Input, Modal, Segmented, message, type MenuProps } from 'antd';
import { ClipboardList, CloudUpload, Download, History, KeyRound, MessageSquareCode, Pencil, Plus, Power, Store, TextCursorInput, Trash2, Upload } from 'lucide-react';
import { useEditionAgentPolicy } from '../../agentEdition';
import {
  getMarketplaceAgentDetail, getMarketplaceAgents, getMyAgentSubmissions, installMarketplaceAgent, submitAgentToMarketplace, withdrawAgentSubmission,
} from '../../api';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { useAgentStore, type UserAgentItem } from '../../stores/agentStore';
import { useAuthStore } from '../../stores/authStore';
import type { AgentMarketSubmission, AgentMarketplaceFetchers } from '../../types';
import { sortCapabilitiesByCreation } from '../../utils/capabilityOrder';
import { AGENT_MARKETPLACE_CATEGORIES } from '../../utils/constants';
import { saveBlob } from '../../utils/download';
import { ABILITY_TAB_TITLE } from '../catalog/abilityTabs';
import { CapabilityChanges } from '../catalog/CapabilityChanges';
import { CapabilityLibrary, LibraryDetail, useLibrarySelection, useMarketGroups, type LibraryGroup, type LibraryRow } from '../catalog/library';
import { LibraryEmpty } from '../catalog/LibraryEmpty';
import { ListingCard } from '../catalog/ListingCard';
import { useDeviceCapability } from '../catalog/useDeviceCapability';
import { useLibraryPage, type LibraryTab } from '../catalog/useLibraryPage';
import { useListings } from '../catalog/useListings';
import { ChannelBotsPanel } from '../settings/ChannelBotsPanel';
import { Row, confirmDanger } from '../ui';
import { AgentApi } from './AgentApi';
import { AgentDetail } from './AgentDetail';
import { AgentEditor } from './AgentEditor';
import { AgentHistory } from './AgentHistory';
import { AgentIcon } from './AgentIcon';
import { useAgentMarket } from './useAgentMarket';
import { searchGroups } from '../catalog/library/selection';

const NEW = '__new__';
const MARKET: AgentMarketplaceFetchers = { loadList: getMarketplaceAgents, loadDetail: getMarketplaceAgentDetail, install: installMarketplaceAgent };
const listingTarget = (listing: AgentMarketSubmission) => listing.agent_id;
type Task = 'edit' | 'apply' | 'rename' | 'history' | 'bots' | 'api' | 'changes';

export function AgentPanel() {
  const { agents, loading, fetchAgents, deleteAgent, updateAgent, toggleBuiltinAgent, fetchAvailableResources, availableResources, importAgents, exportAgent } = useAgentStore(useShallow(s => ({
    agents: s.agents, loading: s.loading, fetchAgents: s.fetchAgents, deleteAgent: s.deleteAgent,
    updateAgent: s.updateAgent, toggleBuiltinAgent: s.toggleBuiltinAgent,
    fetchAvailableResources: s.fetchAvailableResources, availableResources: s.availableResources,
    importAgents: s.importAgents, exportAgent: s.exportAgent
  })));
  const { title } = usePanelHeader('agents', { title: t(ABILITY_TAB_TITLE.agents) });
  const user = useAuthStore(state => state.authUser);
  // can_add_agent 管新建、导入和上架；没有它也能看、能启停、能改名
  const canAdd = user?.can_add_agent === true;
  const canInstall = user?.can_install_market_agent === true;
  const policy = useEditionAgentPolicy();
  const device = useDeviceCapability('agent');
  const { tab, setTab, query, setQuery } = useLibraryPage();
  // 正在做的事。换一项就结束
  const [task, setTask] = useState<{ id: string; kind: Task } | null>(null);
  const [listingsOpen, setListingsOpen] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const listings = useListings({ enabled: canAdd, load: getMyAgentSubmissions, withdraw: withdrawAgentSubmission, targetOf: listingTarget });
  useEffect(() => { void fetchAgents(); }, [fetchAgents]);

  const canEdit = (agent: UserAgentItem) => agent.owner_type === 'user' || policy.canManage(agent);
  const begin = (id: string, kind: Task) => { selection.select(id); setTask({ id, kind }); };
  const toggle = async (agent: UserAgentItem) => {
    try {
      if (agent.owner_type === 'builtin' || agent.owner_type === 'admin') await toggleBuiltinAgent(agent.agent_id, !agent.is_enabled);
      else await updateAgent(agent.agent_id, { is_enabled: !agent.is_enabled });
    } catch (error) { message.error((error as Error).message || t('操作失败')); }
  };
  const download = async (agent: UserAgentItem) => {
    try { saveBlob(await exportAgent(agent.agent_id), `${agent.name}.md`); }
    catch (error) { message.error(t('导出失败：{msg}', { msg: (error as Error).message })); }
  };
  const remove = (agent: UserAgentItem) => confirmDanger({
    title: t('删除“{name}”？', { name: agent.name }), content: t('它的机器人和 API 密钥会一起失效，不能恢复。'),
    onOk: async () => {
      try { await deleteAgent(agent.agent_id); selection.close(); }
      catch (error) { message.error((error as Error).message || t('删除失败')); }
    },
  });
  const menuOf = (agent: UserAgentItem): MenuProps['items'] => {
    const id = agent.agent_id;
    const editable = canEdit(agent);
    return [
      device(agent.name).installId && { key: 'changes', icon: <CloudUpload />, label: t('提交到云端'), onClick: () => begin(id, 'changes') },
      editable && !canAdd && { key: 'rename', icon: <TextCursorInput />, label: t('重命名'), onClick: () => begin(id, 'rename') },
      agent.owner_type === 'user' && canAdd && listings.menuItem(id, agent.name, () => begin(id, 'apply')),
      agent.owner_type !== 'builtin' && { key: 'history', icon: <History />, label: t('变更记录'), onClick: () => begin(id, 'history') },
      editable && user?.can_create_channel_bot === true && { key: 'bots', icon: <MessageSquareCode />, label: t('渠道机器人'), onClick: () => begin(id, 'bots') },
      editable && user?.can_use_api_key === true && { key: 'api', icon: <KeyRound />, label: t('API 调用'), onClick: () => begin(id, 'api') },
      { key: 'export', icon: <Download />, label: t('导出'), onClick: () => void download(agent) },
      (editable || agent.owner_type === 'builtin' || agent.owner_type === 'admin') && { key: 'power', icon: <Power />, label: agent.is_enabled ? t('停用') : t('启用'), onClick: () => void toggle(agent) },
      ...(editable ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => remove(agent) }] : []),
    ].filter(Boolean) as MenuProps['items'];
  };
  const rowOf = (agent: UserAgentItem): LibraryRow => {
    const { note, installId } = device(agent.name);
    return {
      id: agent.agent_id, name: agent.name, icon: <AgentIcon agent={agent} size={18} />, menu: menuOf(agent), note, ...listings.rowState(agent.agent_id),
      action: installId ? <Button size="small" onClick={() => begin(agent.agent_id, 'changes')}>{t('提交')}</Button> : undefined,
    };
  };

  const library = sortCapabilitiesByCreation(agents);
  const needle = query.trim().toLowerCase();
  const matched = library.filter(agent => !needle || `${agent.name} ${agent.description || ''}`.toLowerCase().includes(needle));
  const rejected = (agent: UserAgentItem) => listings.of(agent.agent_id)?.status === 'rejected';
  const on = matched.filter(agent => agent.is_enabled && !rejected(agent));
  const groups: LibraryGroup[] = [
    { key: 'todo', title: t('待处理'), rows: matched.filter(rejected).map(rowOf) },
    { key: 'mine', title: t('我建的'), rows: [...(task?.id === NEW ? [{ id: NEW, name: t('新智能体'), icon: <AgentIcon agent={{ agent_id: NEW, name: '', avatar: null }} size={18} /> }] : []), ...on.filter(agent => agent.owner_type === 'user').map(rowOf)] },
    { key: 'company', title: t('公司'), rows: on.filter(agent => agent.owner_type !== 'user').map(rowOf) },
    { key: 'off', title: t('停用'), folded: !needle, rows: matched.filter(agent => !agent.is_enabled && !rejected(agent)).map(rowOf) },
  ];
  const market = useAgentMarket({
    active: canInstall && (tab === 'market' || !!needle), fetchers: MARKET, scopeLabel: t('仅自己可用'), onInstalled: () => void fetchAgents(),
    open: item => {
      const agent = library.find(row => row.owner_type === 'user' && row.name === item.name);
      return agent && (() => { setTab('installed'); setQuery(''); selection.select(agent.agent_id); });
    },
  });
  const { groups: marketGroups, filter } = useMarketGroups(market, query);
  const inMarket = tab === 'market';
  const shown = inMarket ? marketGroups : searchGroups(groups, marketGroups, needle);
  const selection = useLibrarySelection(shown);
  if (task && task.id !== selection.id) setTask(null);
  const selected = library.find(agent => agent.agent_id === selection.id);
  // Only an agent's detail shows resource names; the list does not need them.
  const needResources = !!selected && !availableResources;
  useEffect(() => { if (needResources) void fetchAvailableResources(); }, [needResources, fetchAvailableResources]);
  const doing = task && task.id === selection.id ? task.kind : undefined;
  const listing = selected && listings.of(selected.agent_id);
  const done = () => setTask(null);

  const create = () => { setTab('installed'); setQuery(''); begin(NEW, 'edit'); };
  const importFile = async (file?: File) => {
    if (!file) return;
    try { message.success(t('已导入 {n} 个智能体', { n: await importAgents(file) })); }
    catch (error) { message.error(t('导入失败：{msg}', { msg: (error as Error).message })); }
  };
  const addMenu: MenuProps['items'] = [
    ...(canAdd ? [{ key: 'write', icon: <Pencil />, label: t('手动创建'), onClick: create }, { key: 'import', icon: <Upload />, label: t('导入智能体'), onClick: () => fileInput.current?.click() }] : []),
    ...(canInstall ? [{ key: 'market', icon: <Store />, label: t('从市场安装'), onClick: () => setTab('market') }] : []),
    ...(canAdd ? [{ type: 'divider' as const }, { key: 'listings', icon: <ClipboardList />, label: t('我的上架申请'), onClick: () => { setListingsOpen(true); void listings.reload(); } }] : []),
  ];

  const renderSelected = (agent: UserAgentItem) => {
    const id = agent.agent_id;
    if (doing === 'edit') return <AgentEditor key={id} agent={agent} onSaved={done} onClose={done} />;
    if (doing === 'history') return <AgentHistory agent={agent} onBack={done} />;
    if (doing === 'api') return <AgentApi key={id} agent={agent} onBack={done} onEnable={() => void toggle(agent)} />;
    if (doing === 'bots') return <LibraryDetail title={t('{name}的机器人', { name: agent.name })} onBack={done}><ChannelBotsPanel agentId={id} agentName={agent.name} /></LibraryDetail>;
    if (doing === 'changes') return <CapabilityChanges key={id} name={agent.name} installId={device(agent.name).installId ?? ''} onClose={done} />;
    if (doing === 'rename') return <AgentRename key={id} agent={agent} onClose={done} />;
    const edit = canEdit(agent) && canAdd ? () => begin(id, 'edit') : undefined;
    return <AgentDetail key={id} agent={agent} resources={availableResources} source={device(agent.name).source} menu={menuOf(agent)} onEdit={edit}>
      {doing === 'apply' ? <ListingCard title={t('上架后全公司都能装')} categories={AGENT_MARKETPLACE_CATEGORIES} summary={agent.description} rejected={listing?.status === 'rejected' ? listing.review_note : undefined} onClose={done}
        onSubmit={async ({ category, summary, note }) => { await submitAgentToMarketplace({ agent_id: id, category, summary, note }); await listings.reload(); }} />
        : listings.rejection(id, edit, () => begin(id, 'apply'))}
    </AgentDetail>;
  };

  return <>
    <CapabilityLibrary title={title} groups={shown} selection={selection} loading={inMarket ? market.loading : loading} error={inMarket ? market.error : null} onRetry={() => void market.reload()}
      search={{ value: query, onChange: setQuery }}
      tabs={canInstall && <Segmented<LibraryTab> value={tab} onChange={next => { setTab(next); selection.close(); }} options={[{ value: 'installed', label: t('已安装') }, { value: 'market', label: t('市场') }]} />}
      filter={inMarket && filter}
      actions={(canAdd || canInstall) && <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: addMenu }}><Button size="small" icon={<Plus />}>{t('新建')}</Button></Dropdown>}
      empty={<LibraryEmpty query={query} title={t('暂无智能体')} onMarket={canInstall && !inMarket ? () => setTab('market') : undefined} onCreate={canAdd ? create : undefined} />}>
      {selection.id === NEW ? <AgentEditor key={NEW} onClose={() => { done(); selection.close(); }} onSaved={id => { done(); selection.select(id); }} />
        : inMarket || !selected ? selection.id && market.detail(selection.id.replace(/^market:/, '')) : renderSelected(selected)}
    </CapabilityLibrary>
    {market.dialogs}
    <input ref={fileInput} type="file" accept=".md,.zip,.json" hidden onChange={event => { void importFile(event.target.files?.[0]); event.target.value = ''; }} />
    <Modal title={t('我的上架申请')} open={listingsOpen} onCancel={() => setListingsOpen(false)} footer={null} width={460} centered>
      {listings.listings.map(item => <Row key={item.submission_id} icon={<AgentIcon agent={{ agent_id: item.agent_id, name: item.name, avatar: item.avatar ?? null }} size={18} />} title={item.name}
        detail={item.status === 'pending' ? t('审核中') : item.status === 'approved' ? t('已上架') : item.review_note || t('被驳回')} error={item.status === 'rejected'}
        actions={item.status === 'pending' ? <Button size="small" onClick={() => listings.confirmCancel(item, item.name)}>{t('撤回')}</Button>
          : item.status === 'rejected' && <Button size="small" onClick={() => { setListingsOpen(false); setTab('installed'); setQuery(''); begin(item.agent_id, 'edit'); }}>{t('修改')}</Button>} />)}
      {!listings.listings.length && <div>{t('暂无上架申请')}</div>}
    </Modal>
  </>;
}

/** 没有新建权限时只能改名。 */
function AgentRename({ agent, onClose }: { agent: UserAgentItem; onClose: () => void }) {
  const updateAgent = useAgentStore(state => state.updateAgent);
  const [name, setName] = useState(agent.name);
  const [saving, setSaving] = useState(false);
  const save = async () => {
    if (!name.trim()) return;
    setSaving(true);
    try { await updateAgent(agent.agent_id, { name: name.trim() }); onClose(); }
    catch (error) { message.error((error as Error).message || t('重命名失败')); setSaving(false); }
  };
  return <LibraryDetail title={<Input className="jx-libName" autoFocus aria-label={t('名称')} value={name} maxLength={255} onChange={event => setName(event.target.value)} onPressEnter={() => void save()} />} actions={<>
    <Button type="primary" size="small" loading={saving} disabled={!name.trim()} onClick={() => void save()}>{t('保存')}</Button>
    <Button type="text" size="small" onClick={onClose}>{t('取消')}</Button>
  </>} />;
}

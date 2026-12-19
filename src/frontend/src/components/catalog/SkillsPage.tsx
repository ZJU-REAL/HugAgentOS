import { useMemo, useRef, useState, useCallback, type ReactNode } from 'react';
import { Button, Dropdown, Segmented, message, type MenuProps } from 'antd';
import { CloudUpload, Download, Pencil, Plus, Power, Store, Trash2, Upload } from 'lucide-react';
import {
  skillMarketSource, deleteMySkill, exportMySkillZip, getMySkillSubmissions, submitSkillToMarketplace, uploadMySkill, withdrawSkillSubmission,
} from '../../api';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { useAuthStore, useCatalogStore } from '../../stores';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useDesktopCapabilityStore } from '../../stores/desktopCapabilityStore';
import type { MarketplaceSubmission, SkillItem } from '../../types';
import { sortCapabilitiesByCreation } from '../../utils/capabilityOrder';
import { type DeviceCapabilityItem, getMySkill } from '../../api';
import { AskCard, confirmDanger } from '../ui';
import { CapabilityChanges } from './CapabilityChanges';
import { CapabilityLibrary, useLibrarySelection, useMarketGroups, type LibraryGroup, type LibraryRow, LibraryDetail, LibraryFacts, LibraryProse, useMarketDetail } from './library';
import { LibraryEmpty } from './LibraryEmpty';
import { ListingCard } from './ListingCard';
import { stripMarkdown } from '../../utils/markdown';
import { CapabilityComposer } from './CapabilityComposer';
import { SkillEditor } from './SkillEditor';
import { SkillAvatar } from './skillIcons';
import { useDeviceCapability } from './useDeviceCapability';
import { useLibraryPage, type LibraryTab } from './useLibraryPage';
import { useListings } from './useListings';
import { searchGroups } from './library/selection';
import { useSkillMarket } from './useSkillMarket';
import { ABILITY_TAB_TITLE, MARKETPLACE_CATEGORIES } from '../../constants/catalog';

const NEW = '__new__';
const listingTarget = (listing: MarketplaceSubmission) => listing.skill_id;

export function SkillsPage() {
  const { catalog, catalogLoading, fetchCatalog, toggleItem } = useCatalogStore();
  const { title } = usePanelHeader('skills', { title: t(ABILITY_TAB_TITLE.skills) });
  const canAdd = useAuthStore(state => state.authUser?.can_add_skill === true);
  const canInstall = useAuthStore(state => state.authUser?.can_install_market_skill === true);
  const dual = useDeploymentModeStore(state => state.provisionMode === 'dual');
  const deviceSkills = useDesktopCapabilityStore(state => state.kinds.skill.items);
  const discoveryErrors = useDesktopCapabilityStore(state => state.kinds.skill.discoveryErrors);
  const device = useDeviceCapability('skill');
  const { tab, setTab, query, setQuery } = useLibraryPage();
  // 正在做的事：编辑、申请上架、把本机修改提交到云端。换一项就结束
  const [task, setTask] = useState<{ id: string; kind: 'edit' | 'apply' | 'changes' } | null>(null);
  const [uploading, setUploading] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const listings = useListings({ enabled: canAdd, load: getMySkillSubmissions, withdraw: withdrawSkillSubmission, targetOf: listingTarget });

  const skills = useMemo(() => sortCapabilitiesByCreation(dual ? mergeDeviceSkills(catalog.skills, deviceSkills) : catalog.skills), [catalog.skills, deviceSkills, dual]);

  const remove = (skill: SkillItem) => confirmDanger({
    title: t('删除“{name}”？', { name: skill.name }), content: t('它的文件会一起删除，不能恢复。'),
    onOk: async () => {
      try { await deleteMySkill(skill.id); selection.close(); await fetchCatalog(); }
      catch (error) { message.error((error as Error).message || t('删除失败')); }
    },
  });
  const toggle = (skill: SkillItem) => void toggleItem('skills', skill.id, !skill.enabled).catch((error: Error) => message.error(error.message || t('操作失败')));
  const begin = (id: string, kind: NonNullable<typeof task>['kind']) => { selection.select(id); setTask({ id, kind }); };
  const menuOf = (skill: SkillItem): MenuProps['items'] => {
    const mine = skill.owner === 'self';
    const changes = device(skill.id).installId && { key: 'changes', icon: <CloudUpload />, label: t('提交到云端'), onClick: () => begin(skill.id, 'changes') };
    if (skill.owner === 'device') return changes ? [changes] : [];
    return [
      changes,
      mine && canAdd && listings.menuItem(skill.id, skill.name, () => begin(skill.id, 'apply')),
      mine && canAdd && { key: 'export', icon: <Download />, label: t('导出'), onClick: () => void exportMySkillZip(skill.id).catch((error: Error) => message.error(error.message || t('导出失败'))) },
      { key: 'power', icon: <Power />, label: skill.enabled ? t('停用') : t('启用'), onClick: () => toggle(skill) },
      ...(mine ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => remove(skill) }] : []),
    ].filter(Boolean) as MenuProps['items'];
  };

  const rowOf = (skill: SkillItem): LibraryRow => {
    const { note, installId } = device(skill.id);
    return {
      id: skill.id, name: skill.name, icon: <SkillAvatar icon={skill.icon} name={skill.name} size={18} />, menu: menuOf(skill), note, ...listings.rowState(skill.id),
      action: installId ? <Button size="small" onClick={() => begin(skill.id, 'changes')}>{t('提交')}</Button> : undefined,
    };
  };
  const needle = query.trim().toLowerCase();
  const matched = skills.filter(skill => !needle || `${skill.id} ${skill.name} ${skill.desc} ${(skill.tags || []).join(' ')}`.toLowerCase().includes(needle));
  const rejected = (skill: SkillItem) => listings.of(skill.id)?.status === 'rejected';
  const on = matched.filter(skill => skill.enabled && !rejected(skill));
  const groups: LibraryGroup[] = [
    { key: 'todo', title: t('待处理'), rows: matched.filter(rejected).map(rowOf) },
    { key: 'mine', title: t('我建的'), rows: [...(task?.id === NEW ? [{ id: NEW, name: t('新技能'), icon: <SkillAvatar icon="preset:bolt" size={18} /> }] : []), ...on.filter(skill => skill.owner === 'self').map(rowOf)] },
    { key: 'device', title: t('本机'), rows: on.filter(skill => skill.owner === 'device').map(rowOf) },
    { key: 'org', title: t('组织'), rows: on.filter(skill => skill.owner !== 'self' && skill.owner !== 'device').map(rowOf) },
    { key: 'off', title: t('停用'), folded: !needle, rows: matched.filter(skill => !skill.enabled && !rejected(skill)).map(rowOf) },
  ];

  const market = useSkillMarket({
    active: canInstall && (tab === 'market' || !!needle), fetchers: skillMarketSource, scopeLabel: t('仅自己可用'), onInstalled: () => void fetchCatalog(),
    open: item => {
      const installed = skills.find(skill => skill.id === item.slug || skill.name === item.display_name);
      return installed && (() => { setTab('installed'); setQuery(''); selection.select(installed.id); });
    },
  });
  const { groups: marketGroups, filter } = useMarketGroups(market, query);
  const inMarket = tab === 'market';
  const shown = inMarket ? marketGroups : searchGroups(groups, marketGroups, needle);
  const selection = useLibrarySelection(shown);
  if (task && task.id !== selection.id) setTask(null);
  const selected = skills.find(skill => skill.id === selection.id);
  const doing = task && task.id === selection.id ? task.kind : undefined;
  const listing = selected && listings.of(selected.id);

  const create = () => { setTab('installed'); setQuery(''); begin(NEW, 'edit'); };
  const upload = async (file?: File) => {
    if (!file) return;
    if (!file.name.endsWith('.zip')) { message.error(t('请上传 .zip 技能包')); return; }
    setUploading(true);
    try { await uploadMySkill(file); message.success(t('技能已上传')); await fetchCatalog(); }
    catch (error) { message.error((error as Error).message || t('上传失败')); }
    finally { setUploading(false); }
  };
  const addMenu: MenuProps['items'] = [
    ...(canAdd ? [{ key: 'write', icon: <Pencil />, label: t('手动创建'), onClick: create }, { key: 'upload', icon: <Upload />, label: t('上传技能包'), onClick: () => fileInput.current?.click() }] : []),
    ...(canInstall ? [{ key: 'market', icon: <Store />, label: t('从市场安装'), onClick: () => setTab('market') }] : []),
  ];

  return <>
    <CapabilityLibrary title={title} groups={shown} selection={selection} loading={inMarket ? market.loading : catalogLoading} error={inMarket ? market.error : null} onRetry={() => void market.reload()}
      search={{ value: query, onChange: setQuery }}
      tabs={canInstall && <Segmented<LibraryTab> value={tab} onChange={next => { setTab(next); selection.close(); }} options={[{ value: 'installed', label: t('已安装') }, { value: 'market', label: t('市场') }]} />}
      filter={inMarket && filter}
      actions={addMenu.length > 0 && <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: addMenu }}><Button size="small" icon={<Plus />} loading={uploading}>{t('新建')}</Button></Dropdown>}
      notice={!inMarket && dual && discoveryErrors.map(error => <AskCard key={error.folder} title={t('{folder} 没有读到', { folder: error.folder })}>
        {error.code === 'name_conflict' ? t('已经有同名技能，没有覆盖') : t('文件夹不完整，或还没复制完')}
      </AskCard>)}
      empty={<LibraryEmpty query={query} title={t('暂无技能')} onMarket={canInstall && !inMarket ? () => setTab('market') : undefined} onCreate={canAdd ? create : undefined} />}>
      {selection.id === NEW ? <SkillEditor key={NEW} skillId={null} onClose={() => { setTask(null); selection.close(); }} onSaved={id => { setTask(null); selection.select(id); }} />
        : inMarket || !selected ? selection.id && market.detail(selection.id.replace(/^market:/, ''))
          : doing === 'edit' ? <SkillEditor key={selected.id} skillId={selected.id} onClose={() => setTask(null)} onSaved={() => setTask(null)} />
            : doing === 'changes' ? <CapabilityChanges key={selected.id} name={selected.name} installId={device(selected.id).installId ?? ''} onClose={() => setTask(null)} />
              : <SkillDetail key={selected.id} skill={selected} menu={menuOf(selected)} source={device(selected.id).source} onEdit={selected.owner === 'self' && canAdd ? () => begin(selected.id, 'edit') : undefined}>
                {doing === 'apply' ? <ListingCard title={t('上架后全组织都能装')} categories={MARKETPLACE_CATEGORIES} rejected={listing?.status === 'rejected' ? listing.review_note : undefined} onClose={() => setTask(null)}
                  onSubmit={async ({ category, summary, note }) => { await submitSkillToMarketplace({ skill_id: selected.id, category, summary, note }); await listings.reload(); }} />
                  : listings.rejection(selected.id, canAdd ? () => begin(selected.id, 'edit') : undefined, () => begin(selected.id, 'apply'))}
              </SkillDetail>}
    </CapabilityLibrary>
    {market.dialogs}
    <input ref={fileInput} type="file" accept=".zip" hidden onChange={event => { void upload(event.target.files?.[0]); event.target.value = ''; }} />
  </>;
}

interface SkillDetailProps { skill: SkillItem; menu: MenuProps['items']; source?: string; onEdit?: () => void; /** 要处理的事、申请上架 */ children?: ReactNode }

function SkillDetail({ skill, menu, source, onEdit, children }: SkillDetailProps) {
  const mine = skill.owner === 'self';
  // 自己的技能能看到正文和文件；读不到就只显示目录里的介绍
  const load = useCallback(async (id: string) => (mine ? getMySkill(id).catch(() => null) : null), [mine]);
  const { data } = useMarketDetail(skill.id, load);
  const body = data?.instructions || skill.detail;
  return <LibraryDetail icon={<SkillAvatar icon={skill.icon} name={skill.name} size={24} />} title={skill.name} menu={menu}
    actions={onEdit && <Button size="small" onClick={onEdit}>{t('编辑')}</Button>}
    footer={skill.enabled && <CapabilityComposer key={skill.id} placeholder={t('输入任务，使用“{name}”', { name: skill.name })} use={{ activeSkill: { id: skill.id, name: skill.name } }} />}>
    {children}
    {(mine || !body) && skill.desc && <div>{stripMarkdown(skill.desc)}</div>}
    <LibraryProse markdown={body} />
    <LibraryFacts items={[
      { label: t('文件'), value: data?.extra_files?.map(file => file.filename).join(t('、')) },
      { label: t('标签'), value: skill.tags?.filter(tag => !tag.startsWith('ontology:')).join(t('、')) },
      { label: t('来源'), value: source },
      { label: t('版本'), value: skill.version && `v${skill.version.replace(/^v/i, '')}` },
    ]} />
  </LibraryDetail>;
}

function mergeDeviceSkills(catalog: SkillItem[], device: DeviceCapabilityItem[]): SkillItem[] {
  const merged = [...catalog];
  const ids = new Set(catalog.map((item) => item.id));
  for (const item of device) {
    if (item.kind !== 'skill' || item.source !== 'local' || ids.has(item.runtime_name)) continue;
    ids.add(item.runtime_name);
    merged.push({
      id: item.runtime_name, name: item.display_name || item.runtime_name,
      desc: item.description || '', enabled: !!item.enabled, owner: 'device',
      created_at: item.created_at,
    });
  }
  return merged;
}

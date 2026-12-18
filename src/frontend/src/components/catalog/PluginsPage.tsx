import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Dropdown, Form, Input, Segmented, message, type MenuProps } from 'antd';
import { CloudUpload, Pencil, Plus, Power, Store, Trash2, Upload } from 'lucide-react';
import { getInstalledPluginDetail, importPlugin, setInstalledPluginMeta, setPluginEnabled, uninstallPlugin, updateCatalogItem } from '../../api';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { useAuthStore, useCatalogStore, usePluginStore, usePluginUiStore } from '../../stores';
import type { InstalledPluginDetail, InstalledPluginItem, PluginImportReport } from '../../types';
import { sortCapabilitiesByCreation } from '../../utils/capabilityOrder';
import { AskCard, confirmDanger } from '../ui';
import { CapabilityChanges } from './CapabilityChanges';
import { CapabilityComposer } from './CapabilityComposer';
import { CapabilityLibrary, DetailError, LibraryDetail, useLibrarySelection, useMarketGroups, type LibraryGroup, type LibraryRow } from './library';
import { LibraryEmpty } from './LibraryEmpty';
import { PluginComponentDetail, PluginDetailView, type SelectedComponent } from './PluginDetails';
import { PluginAvatar, PluginIconPicker } from './PluginIconPicker';
import { useDeviceCapability } from './useDeviceCapability';
import { useLibraryPage, type LibraryTab } from './useLibraryPage';
import { usePluginMcpAuthorization } from './usePluginMcpAuthorization';
import { searchGroups } from './library/selection';
import { usePluginMarket } from './usePluginMarket';
import { ABILITY_TAB_TITLE } from '../../constants/catalog';

const componentId = (component: SelectedComponent) => (component.kind === 'skill' ? component.data.skill_id : component.data.server_id);

export function PluginsPage() {
  const fetchCatalog = useCatalogStore(state => state.fetchCatalog);
  const installed = usePluginStore(state => state.installed);
  const { title } = usePanelHeader('plugins', { title: t(ABILITY_TAB_TITLE.plugins) });
  const canImport = useAuthStore(state => state.authUser?.can_import_plugin === true);
  const canInstall = useAuthStore(state => state.authUser?.can_install_market_plugin === true);
  const device = useDeviceCapability('plugin');
  const { tab, setTab, query, setQuery } = useLibraryPage();
  const [loading, setLoading] = useState(true);
  const [importing, setImporting] = useState(false);
  const [detail, setDetail] = useState<InstalledPluginDetail | null>(null);
  const [detailError, setDetailError] = useState('');
  const [component, setComponent] = useState<{ kind: SelectedComponent['kind']; id: string } | null>(null);
  const [task, setTask] = useState<{ id: string; kind: 'rename' | 'changes' } | null>(null);
  const [report, setReport] = useState<{ id: string; report: PluginImportReport } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const refresh = useCallback(() => usePluginStore.getState().fetchInstalled(true).finally(() => setLoading(false)), []);
  useEffect(() => { void refresh(); }, [refresh]);
  // 装、卸、启停都会影响技能和连接器目录、插件自带的界面，一起重新读
  const afterChange = useCallback(() => Promise.all([refresh(), fetchCatalog(), usePluginUiStore.getState().fetchContributions(true)]), [refresh, fetchCatalog]);

  const begin = (id: string, kind: NonNullable<typeof task>['kind']) => { selection.select(id); setTask({ id, kind }); };
  const toggle = async (plugin: InstalledPluginItem) => {
    try { await setPluginEnabled(plugin.install_id, plugin.enabled === false); await afterChange(); await loadDetail(); }
    catch (error) { message.error((error as Error).message || t('操作失败')); }
  };
  const remove = (plugin: InstalledPluginItem) => confirmDanger({
    title: t('卸载“{name}”？', { name: plugin.name }), content: t('它的技能和连接器会一起移除。'), okText: t('卸载'),
    onOk: async () => {
      try { await uninstallPlugin(plugin.install_id); selection.close(); await afterChange(); }
      catch (error) { message.error((error as Error).message || t('卸载失败')); }
    },
  });
  const menuOf = (plugin: InstalledPluginItem): MenuProps['items'] => [
    device(plugin.slug).installId && { key: 'changes', icon: <CloudUpload />, label: t('提交到云端'), onClick: () => begin(plugin.install_id, 'changes') },
    !plugin.is_global && { key: 'rename', icon: <Pencil />, label: t('编辑名称和图标'), onClick: () => begin(plugin.install_id, 'rename') },
    { key: 'power', icon: <Power />, label: plugin.enabled === false ? t('启用') : t('停用'), onClick: () => void toggle(plugin) },
    ...(plugin.is_global ? [] : [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('卸载'), onClick: () => remove(plugin) }]),
  ].filter(Boolean) as MenuProps['items'];
  const rowOf = (plugin: InstalledPluginItem): LibraryRow => {
    const { note, installId } = device(plugin.slug);
    return {
      id: plugin.install_id, name: plugin.name, icon: <PluginAvatar icon={plugin.icon} name={plugin.name} />, menu: menuOf(plugin), note,
      action: installId ? <Button size="small" onClick={() => begin(plugin.install_id, 'changes')}>{t('提交')}</Button> : undefined,
    };
  };

  const plugins = sortCapabilitiesByCreation(installed);
  const needle = query.trim().toLowerCase();
  const matched = plugins.filter(plugin => !needle || `${plugin.name} ${plugin.description} ${plugin.slug}`.toLowerCase().includes(needle));
  const on = matched.filter(plugin => plugin.enabled !== false);
  const groups: LibraryGroup[] = [
    { key: 'mine', title: t('我的'), rows: on.filter(plugin => !plugin.is_global).map(rowOf) },
    { key: 'org', title: t('组织'), rows: on.filter(plugin => plugin.is_global).map(rowOf) },
    { key: 'off', title: t('停用'), folded: !needle, rows: matched.filter(plugin => plugin.enabled === false).map(rowOf) },
  ];
  const market = usePluginMarket({
    active: canInstall && (tab === 'market' || !!needle), scopeLabel: t('仅自己可用'),
    onInstalled: result => { setReport({ id: result.install_id, report: result.import_report }); void afterChange(); },
    open: entry => {
      const plugin = plugins.find(item => item.slug === entry.slug);
      return plugin && (() => { setTab('installed'); setQuery(''); selection.select(plugin.install_id); });
    },
  });
  const { groups: marketGroups, filter } = useMarketGroups(market, query);
  const inMarket = tab === 'market';
  const shown = inMarket ? marketGroups : searchGroups(groups, marketGroups, needle);
  const selection = useLibrarySelection(shown);
  if (task && task.id !== selection.id) setTask(null);
  const selected = inMarket ? undefined : plugins.find(plugin => plugin.install_id === selection.id);
  const selectedId = selected?.install_id ?? '';
  const doing = task && task.id === selectedId ? task.kind : undefined;

  const latest = useRef('');
  const loadDetail = useCallback(async () => {
    if (!selectedId) return;
    latest.current = selectedId;
    setDetailError('');
    try { const value = await getInstalledPluginDetail(selectedId); if (latest.current === selectedId) setDetail(value); }
    catch (error) { if (latest.current === selectedId) setDetailError((error as Error).message || t('加载详情失败')); }
  }, [selectedId]);
  useEffect(() => { setDetail(null); setComponent(null); void loadDetail(); }, [loadDetail]);

  const authId = detail?.mcp.some(item => item.transport !== 'stdio') ? detail.install_id : null;
  // 登录后才能读到连接器的工具
  const mcpAuth = usePluginMcpAuthorization(authId, loadDetail);
  const opened: SelectedComponent | undefined = (() => {
    if (!detail || !component) return undefined;
    const skill = component.kind === 'skill' ? detail.skills.find(item => item.skill_id === component.id) : undefined;
    const mcp = component.kind === 'mcp' ? detail.mcp.find(item => item.server_id === component.id) : undefined;
    return skill ? { kind: 'skill', data: skill } : mcp ? { kind: 'mcp', data: mcp } : undefined;
  })();

  // 单独开关插件里的一项，和技能页、连接器页是同一个开关
  const toggleComponent = async (target: SelectedComponent, enabled: boolean) => {
    const id = componentId(target);
    const apply = (value: boolean) => setDetail(current => current && {
      ...current,
      skills: current.skills.map(item => (target.kind === 'skill' && item.skill_id === id ? { ...item, enabled: value } : item)),
      mcp: current.mcp.map(item => (target.kind === 'mcp' && item.server_id === id ? { ...item, enabled: value } : item)),
    });
    apply(enabled);
    try { await updateCatalogItem(target.kind === 'skill' ? 'skills' : 'mcp', id, enabled); await afterChange(); }
    catch (error) { apply(!enabled); message.error((error as Error).message || t('操作失败')); }
  };

  const importFile = async (file?: File) => {
    if (!file) return;
    setImporting(true);
    try {
      const result = await importPlugin(file, {});
      message.success(t('已导入插件：{name}', { name: result.name }));
      setReport({ id: result.install_id, report: result.import_report });
      await afterChange();
      setTab('installed');
      setQuery('');
      selection.select(result.install_id);
    } catch (error) { message.error((error as Error).message || t('导入失败')); }
    finally { setImporting(false); }
  };
  const pickFile = () => fileInput.current?.click();
  const addMenu: MenuProps['items'] = [
    ...(canImport ? [{ key: 'import', icon: <Upload />, label: t('导入插件包'), onClick: pickFile }] : []),
    ...(canInstall ? [{ key: 'market', icon: <Store />, label: t('从市场安装'), onClick: () => setTab('market') }] : []),
  ];
  const problems = selected && report?.id === selectedId ? [
    ...(report.report.adapted || []).map(item => `${item.name}${t('：')}${item.note || t('装上了，默认停用')}`), ...(report.report.dropped || []).map(item => `${item.type}/${item.name}${t('：')}${item.reason}`),
  ] : [];

  return <>
    <CapabilityLibrary title={title} groups={shown} selection={selection} loading={inMarket ? market.loading : loading} error={inMarket ? market.error : null} onRetry={() => void market.reload()}
      search={{ value: query, onChange: setQuery }}
      tabs={canInstall && <Segmented<LibraryTab> value={tab} onChange={next => { setTab(next); selection.close(); }} options={[{ value: 'installed', label: t('已安装') }, { value: 'market', label: t('市场') }]} />}
      filter={inMarket && filter}
      actions={addMenu.length > 0 && <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: addMenu }}><Button size="small" icon={<Plus />} loading={importing}>{t('导入')}</Button></Dropdown>}
      empty={<LibraryEmpty query={query} title={t('暂无插件')} onMarket={canInstall && !inMarket ? () => setTab('market') : undefined} onCreate={canImport ? pickFile : undefined} createText={t('导入插件包')} />}>
      {!selected ? selection.id && market.detail(selection.id.replace(/^market:/, ''))
        : doing === 'changes' ? <CapabilityChanges key={selectedId} name={selected.name} installId={device(selected.slug).installId ?? ''} onClose={() => setTask(null)} />
          : doing === 'rename' ? <PluginNameForm key={selectedId} plugin={selected} onClose={() => setTask(null)} onSaved={async () => { setTask(null); await afterChange(); await loadDetail(); }} />
            : opened ? <PluginComponentDetail component={opened} onBack={() => setComponent(null)} onToggle={(target, enabled) => void toggleComponent(target, enabled)} mcpAuth={mcpAuth} />
              : detail ? <PluginDetailView pluginDetail={detail} menu={menuOf(selected)} mcpAuth={mcpAuth} onToggle={(target, enabled) => void toggleComponent(target, enabled)} openComponent={target => setComponent({ kind: target.kind, id: componentId(target) })}
                onUpgradeChanged={async () => { await afterChange(); await loadDetail(); }}
                footer={selected.enabled !== false && selected.callable !== false && <CapabilityComposer key={selectedId} placeholder={t('输入任务，使用“{name}”', { name: selected.name })} use={{ activePlugin: { id: selectedId, name: selected.name } }} />}>
                {problems.length > 0 && <AskCard title={t('安装完成，{n} 项不可用', { n: problems.length })} actions={<Button type="primary" size="small" onClick={() => setReport(null)}>{t('知道了')}</Button>}>{problems.map(text => <div key={text}>{text}</div>)}</AskCard>}
              </PluginDetailView>
                : <LibraryDetail icon={<PluginAvatar icon={selected.icon} name={selected.name} size={24} />} title={selected.name} menu={menuOf(selected)}><DetailError reason={detailError} onRetry={() => void loadDetail()} /></LibraryDetail>}
    </CapabilityLibrary>
    <input ref={fileInput} type="file" accept=".zip" hidden onChange={event => { void importFile(event.target.files?.[0]); event.target.value = ''; }} />
  </>;
}

/** 改自己导入的插件在列表里的名称、图标和分类。 */
function PluginNameForm({ plugin, onSaved, onClose }: { plugin: InstalledPluginItem; onSaved: () => Promise<void>; onClose: () => void }) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const save = async (values: { display_name?: string; category?: string; icon?: string }) => {
    setSaving(true);
    try { await setInstalledPluginMeta(plugin.install_id, { display_name: values.display_name ?? '', category: values.category ?? '', icon: values.icon ?? '' }); await onSaved(); }
    catch (error) { message.error((error as Error).message || t('保存失败')); setSaving(false); }
  };
  return <Form form={form} component={false} initialValues={{ display_name: plugin.name, category: plugin.category, icon: plugin.icon || '' }} onFinish={values => void save(values)}>
    <LibraryDetail title={<>
      <Form.Item name="icon" noStyle><PluginIconPicker /></Form.Item>
      <Form.Item name="display_name" noStyle><Input className="jx-libName" autoFocus aria-label={t('名称')} maxLength={60} onPressEnter={form.submit} /></Form.Item>
      <Form.Item name="category" noStyle><Input className="jx-libCategory" aria-label={t('分类')} placeholder={t('分类')} maxLength={30} onPressEnter={form.submit} /></Form.Item>
    </>} actions={<>
      <Button type="primary" size="small" loading={saving} onClick={form.submit}>{t('保存')}</Button>
      <Button type="text" size="small" onClick={onClose}>{t('取消')}</Button>
    </>} />
  </Form>;
}

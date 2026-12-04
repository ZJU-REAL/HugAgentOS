import { usePluginMcpAuthorization } from './usePluginMcpAuthorization';
import { PluginComponentDetail, PluginDetailView, PluginIcon, type SelectedComponent } from './PluginDetails';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { motion } from 'motion/react';
import { Tag, Input, Button, Modal, Form, Popconfirm, message, Empty, Spin, Dropdown } from 'antd';
import {
  SearchOutlined, LeftOutlined, ApiOutlined, DeleteOutlined, PlusOutlined, DownOutlined,
  AppstoreAddOutlined, EditOutlined, UploadOutlined, CheckCircleOutlined, WarningOutlined, StopOutlined,
} from '@ant-design/icons';
import { t } from '../../i18n';
import { stripMarkdown } from '../../utils/markdown';
import { DeviceCapabilityBadge } from './DeviceCapabilityBadge';
import { useCatalogStore, useAuthStore, usePluginStore, usePluginUiStore } from '../../stores';
import { staggerStyle } from '../../utils/motionTokens';
import { DRILL_IN_BACK, DRILL_IN_DETAIL } from '../../utils/motionVariants';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { ABILITY_TAB_TITLE } from './abilityTabs';
import { PluginIconPicker } from './PluginIconPicker';
import { CardTail } from '../common/CardTail';
import { sortCapabilitiesByCreation } from '../../utils/capabilityOrder';
import { COMPACT_MODAL_PROPS } from '../common/modalLayout';
import {
  listPlugins, getInstalledPluginDetail,
  installPlugin, importPlugin, uninstallPlugin, setPluginEnabled, setInstalledPluginMeta, updateCatalogItem,
} from '../../api';
import type {
  PluginListItem, InstalledPluginItem, InstalledPluginDetail,
  PluginImportReport, PluginRequiredSecret,
} from '../../types';

type Level = 'list' | 'plugin' | 'component';
function normSecret(s: string | PluginRequiredSecret): PluginRequiredSecret {
  return typeof s === 'string' ? { key: s, label: s, required: true } : s;
}

export function PluginsPage() {
  const fetchCatalog = useCatalogStore((s) => s.fetchCatalog);
  const { manageQuery, setManageQuery, panelEntryNonce } = useCatalogStore();
  const canImportPlugin = useAuthStore((s) => s.authUser?.can_import_plugin === true);
  const canInstallMarketPlugin = useAuthStore((s) => s.authUser?.can_install_market_plugin === true);
  const { title, subtitle } = usePanelHeader('plugins', {
    title: t(ABILITY_TAB_TITLE.plugins),
    subtitle: t('插件把成套的技能与连接器打包成一个整体，安装后即可整组启用。'),
  });

  const [loading, setLoading] = useState(false);
  const [market, setMarket] = useState<PluginListItem[]>([]);
  const installed = usePluginStore((state) => state.installed);
  const [busySlug, setBusySlug] = useState<string | null>(null);
  const [searchVisible, setSearchVisible] = useState(false);
  const [marketOpen, setMarketOpen] = useState(false);
  const [navDir, setNavDir] = useState<'detail' | 'list' | null>(null);

  // drill-in：list → plugin → component
  const [level, setLevel] = useState<Level>('list');
  const [pluginDetail, setPluginDetail] = useState<InstalledPluginDetail | null>(null);
  const [component, setComponent] = useState<SelectedComponent | null>(null);
  const [toolDetail, setToolDetail] = useState<{ name: string; description?: string } | null>(null);

  // Credentials / import report modals
  const [secretPlugin, setSecretPlugin] = useState<{ slug: string; name: string; secrets: PluginRequiredSecret[] } | null>(null);
  const [secretForm] = Form.useForm();
  const [report, setReport] = useState<{ name: string; report: PluginImportReport } | null>(null);
  const importInputRef = useRef<HTMLInputElement | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [m] = await Promise.all([listPlugins(), usePluginStore.getState().fetchInstalled(true)]);
      setMarket(m);
    } catch (e) {
      message.error((e as Error).message || t('加载插件失败'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  // List refresh and catalog refresh are independent, run in parallel (used after install/uninstall).
  // Also force-refresh the shared pluginStore so the chat input's "+" / "/" menus sync immediately.
  const afterChange = useCallback(async () => {
    await Promise.all([
      refresh(),
      fetchCatalog().catch(() => {}),
      // 插件的界面贡献随安装/卸载生效或消失，和插件列表一起强制重拉。
      usePluginUiStore.getState().fetchContributions(true),
    ]);
  }, [refresh, fetchCatalog]);

  // ── Display metadata edit (my imported/private plugins only; name/category are
  // UI config — the Agent Plugins standard plugin.json carries no display fields) ──
  const [metaTarget, setMetaTarget] = useState<InstalledPluginItem | null>(null);
  const [metaBusy, setMetaBusy] = useState(false);
  const [metaForm] = Form.useForm();

  const openMeta = useCallback((p: InstalledPluginItem) => {
    setMetaTarget(p);
    metaForm.setFieldsValue({ display_name: p.name || '', category: p.category || '', icon: p.icon || '' });
  }, [metaForm]);

  const submitMeta = useCallback(async () => {
    if (!metaTarget) return;
    const values = await metaForm.validateFields().catch(() => null);
    if (!values) return;
    setMetaBusy(true);
    try {
      await setInstalledPluginMeta(metaTarget.install_id, {
        display_name: values.display_name ?? '',
        category: values.category ?? '',
        icon: values.icon ?? '',
      });
      message.success(t('展示信息已保存'));
      setMetaTarget(null);
      await afterChange();
    } catch (e) {
      message.error((e as Error).message || t('保存失败'));
    } finally {
      setMetaBusy(false);
    }
  }, [metaTarget, metaForm, afterChange]);

  // ── Navigation ──
  const openInstalled = useCallback(async (installId: string) => {
    try {
      const d = await getInstalledPluginDetail(installId);
      setPluginDetail(d);
      setNavDir('detail');
      setLevel('plugin');
    } catch (e) { message.error((e as Error).message || t('加载详情失败')); }
  }, []);

  const openComponent = useCallback((c: SelectedComponent) => {
    setComponent(c);
    setNavDir('detail');
    setLevel('component');
  }, []);

  const backToList = useCallback(() => {
    setNavDir('list');
    setLevel('list');
    setPluginDetail(null);
  }, []);

  const backToPlugin = useCallback(() => {
    setNavDir('list');
    setLevel('plugin');
    setComponent(null);
  }, []);

  const openInstallId = pluginDetail?.mcp.some((m) => m.transport !== 'stdio') ? pluginDetail.install_id : null;
  const mcpAuth = usePluginMcpAuthorization(openInstallId, async () => {
    if (!openInstallId) return;
    // Signing in discovers the connector's tools: refresh the plugin and the open connector.
    const detail = await getInstalledPluginDetail(openInstallId);
    setPluginDetail((prev) => (prev?.install_id === openInstallId ? detail : prev));
    setComponent((prev) => {
      const data = prev?.kind === 'mcp' ? detail.mcp.find((m) => m.server_id === prev.data.server_id) : undefined;
      return data ? { kind: 'mcp', data } : prev;
    });
  });

  // ── Install / import / uninstall / toggle ──
  const doInstall = useCallback(async (slug: string, name: string, secrets: Record<string, string>) => {
    setBusySlug(slug);
    try {
      const res = await installPlugin(slug, secrets);
      message.success(t('插件已安装：{name}', { name }));
      setReport({ name, report: res.import_report });
      await afterChange();
    } catch (e) {
      message.error((e as Error).message || t('安装失败'));
    } finally {
      setBusySlug(null);
    }
  }, [afterChange]);

  const handleInstall = useCallback((p: PluginListItem) => {
    const secrets = (p.required_secrets || []).map(normSecret);
    if (secrets.length > 0) {
      setSecretPlugin({ slug: p.slug, name: p.name, secrets });
      secretForm.resetFields();
      return;
    }
    void doInstall(p.slug, p.name, {});
  }, [secretForm, doInstall]);

  const submitSecretInstall = useCallback(async () => {
    if (!secretPlugin) return;
    const values = await secretForm.validateFields().catch(() => null);
    if (!values) return;
    await doInstall(secretPlugin.slug, secretPlugin.name, values as Record<string, string>);
    setSecretPlugin(null);
  }, [secretPlugin, secretForm, doInstall]);

  const handleImportFile = useCallback(async (file: File) => {
    setLoading(true);
    try {
      const res = await importPlugin(file, {});
      message.success(t('已导入插件：{name}', { name: res.name }));
      setReport({ name: res.name, report: res.import_report });
      await afterChange();
    } catch (e) {
      message.error((e as Error).message || t('导入失败'));
    } finally {
      setLoading(false);
    }
  }, [afterChange]);

  const handleUninstall = useCallback(async (installId: string, name: string) => {
    try {
      await uninstallPlugin(installId);
      message.success(t('已卸载：{name}', { name }));
      // When uninstalling from the detail page, return to the list; when uninstalling directly from a list card, stay on the list (avoid a pointless back animation).
      if (level !== 'list') backToList();
      await afterChange();
    } catch (e) { message.error((e as Error).message || t('卸载失败')); }
  }, [afterChange, backToList, level]);

  const handleToggle = useCallback(async (installId: string, enabled: boolean) => {
    try {
      await setPluginEnabled(installId, enabled);
      // Refresh the list (the installed item's enabled flag changed) + catalog + shared store; also refresh the detail when it's open.
      await afterChange();
      if (pluginDetail && pluginDetail.install_id === installId) {
        const d = await getInstalledPluginDetail(installId).catch(() => null);
        if (d) setPluginDetail(d);
      }
    } catch (e) { message.error((e as Error).message || t('操作失败')); }
  }, [afterChange, pluginDetail]);

  // Personal switch for one skill or connector of the open plugin; it writes the same override as the skill and connector libraries.
  const handleToggleComponent = useCallback(async (target: SelectedComponent, enabled: boolean) => {
    const id = target.kind === 'skill' ? target.data.skill_id : target.data.server_id;
    const apply = (value: boolean) => {
      setPluginDetail((prev) => prev && {
        ...prev,
        skills: prev.skills.map((s) => (target.kind === 'skill' && s.skill_id === id ? { ...s, enabled: value } : s)),
        mcp: prev.mcp.map((m) => (target.kind === 'mcp' && m.server_id === id ? { ...m, enabled: value } : m)),
      });
      setComponent((prev) => {
        if (prev?.kind === 'skill' && target.kind === 'skill' && prev.data.skill_id === id) return { kind: 'skill', data: { ...prev.data, enabled: value } };
        if (prev?.kind === 'mcp' && target.kind === 'mcp' && prev.data.server_id === id) return { kind: 'mcp', data: { ...prev.data, enabled: value } };
        return prev;
      });
    };
    apply(enabled);
    try {
      await updateCatalogItem(target.kind === 'skill' ? 'skills' : 'mcp', id, enabled);
    } catch (e) {
      apply(!enabled);
      message.error((e as Error).message || t('操作失败'));
      return;
    }
    await afterChange();
  }, [afterChange]);

  // ── Filter ──
  const query = manageQuery.trim().toLowerCase();
  const installedSlugs = useMemo(() => new Set(installed.map((p) => p.slug)), [installed]);
  const matchText = useCallback((s: string) => !query || s.toLowerCase().includes(query), [query]);
  const shownInstalled = useMemo(
    () => sortCapabilitiesByCreation(installed.filter((p) => matchText(`${p.name} ${p.description} ${p.slug}`))),
    [installed, matchText],
  );
  const shownMarket = useMemo(
    () => market.filter((p) => !installedSlugs.has(p.slug) && matchText(`${p.name} ${p.description} ${p.slug} ${p.category}`)),
    [market, installedSlugs, matchText],
  );
  // The "plugin library" header count only reflects installed plugins (in-library cards); the plugin marketplace is in a modal and not counted.
  const totalCount = installed.length;

  // ════════════ Tool detail (fourth level): full-page display like the skill detail ════════════
  if (toolDetail) {
    return (
      <motion.div key="tool" className="jx-mcp-detailPage" {...(navDir === 'detail' ? DRILL_IN_DETAIL : { initial: false })}>
        <div className="jx-mcp-stickyHeader">
          <button className="jx-mcp-backBtn jx-mcp-backBtn--inline" onClick={() => setToolDetail(null)}>
            <LeftOutlined style={{ fontSize: 14 }} />
          </button>
          <div className="jx-mcp-iconWrap jx-mcp-iconFallback">
            <ApiOutlined style={{ color: '#22c55e' }} />
          </div>
          <span className="jx-mcp-detailName">{toolDetail.name}</span>
        </div>
        <div className="jx-mcp-stickyBody">
          <div className="jx-sk-metaCard">
            <p className="jx-sk-metaDesc" style={{ whiteSpace: 'pre-wrap' }}>
              {stripMarkdown(toolDetail.description) || t('暂无描述')}
            </p>
          </div>
        </div>
      </motion.div>
    );
  }

  if (level === 'component' && component) return <PluginComponentDetail component={component} navDir={navDir} backToPlugin={backToPlugin} setToolDetail={setToolDetail} onToggleComponent={handleToggleComponent} mcpAuth={mcpAuth} />;
  if (level === 'plugin' && pluginDetail) return <PluginDetailView pluginDetail={pluginDetail} navDir={navDir} backToList={backToList} handleToggle={handleToggle} handleUninstall={handleUninstall} openComponent={openComponent} onToggleComponent={handleToggleComponent} onUpgradeChanged={async () => { await afterChange(); setPluginDetail(await getInstalledPluginDetail(pluginDetail.install_id)); }} mcpAuth={mcpAuth} />;

  // ════════════ List (first level) ════════════
  return (
    <motion.div key="list" className="jx-mcp-page" {...(navDir === 'list' ? DRILL_IN_BACK : { initial: false })}>
      <div className="jx-mcp-header">
        <div>
          <h2 className="jx-mcp-title">
            {title}
            <span className="jx-sectionTitleCount">{t('（共 {n} 项）', { n: totalCount })}</span>
          </h2>
          {subtitle ? <p className="jx-mcp-subtitle">{subtitle}</p> : null}
        </div>
        <div className="jx-mcp-headerRight">
          {searchVisible ? (
            <Input allowClear placeholder={t('搜索插件关键词')} className="jx-mcp-searchInput"
              value={manageQuery} onChange={(e) => setManageQuery(e.target.value)} autoFocus
              prefix={<SearchOutlined style={{ color: '#B3B3B3' }} />}
              onBlur={() => { if (!manageQuery) setSearchVisible(false); }} />
          ) : (
            <div className="jx-mcp-searchBox" onClick={() => setSearchVisible(true)}>
              <SearchOutlined style={{ color: '#B3B3B3', fontSize: 14 }} />
              <span className="jx-mcp-searchPlaceholder">{t('搜索插件关键词')}</span>
            </div>
          )}
          {(canImportPlugin || canInstallMarketPlugin) && (
            <>
              {canImportPlugin && (
                <input ref={importInputRef} type="file" accept=".zip" style={{ display: 'none' }}
                  onChange={(e) => { const f = e.target.files?.[0]; if (f) void handleImportFile(f); e.target.value = ''; }} />
              )}
              <Dropdown
                menu={{ items: [
                  canInstallMarketPlugin ? { key: 'market', icon: <AppstoreAddOutlined />, label: t('从插件市场获取'), onClick: () => setMarketOpen(true) } : null,
                  canImportPlugin ? { key: 'upload', icon: <UploadOutlined />, label: t('导入插件包（zip）'), onClick: () => importInputRef.current?.click() } : null,
                ] }}
              >
                <Button type="primary" icon={<PlusOutlined />} style={{ marginLeft: 8 }}>
                  {t('添加插件')} <DownOutlined />
                </Button>
              </Dropdown>
            </>
          )}
        </div>
      </div>

      <Spin spinning={loading}>
        {/* Installed plugins (card grid consistent with the skill library / MCP library). The plugin marketplace is moved into a modal, opened per permission. */}
        {shownInstalled.length === 0 ? (
          <Empty
            description={canInstallMarketPlugin
              ? t('还没有安装插件，点击右上角「添加插件」从插件市场获取')
              : canImportPlugin ? t('还没有安装插件，点击右上角「添加插件」导入插件包') : t('还没有可用插件')}
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            style={{ marginTop: 40 }}
          />
        ) : (
          <div className="jx-mcp-grid jx-anim-stagger" style={{ '--stagger-step': '30ms' } as React.CSSProperties}
            key={`pi-${panelEntryNonce}`}>
            {shownInstalled.map((p, idx) => (
              <div key={p.install_id} className="jx-mcp-card jx-card-lift" style={staggerStyle(idx)}
                onClick={() => void openInstalled(p.install_id)}>
                <div className="jx-mcp-cardTop">
                  <PluginIcon icon={p.icon} />
                  <div className="jx-mcp-cardNameGroup">
                    <span className="jx-mcp-cardName">{p.name}</span>
                    <DeviceCapabilityBadge kind="plugin" runtimeName={p.slug} />
                  </div>
                  {/* Users can enable/disable for themselves (global plugins are also a personal switch, not affecting each other);
                      non-global plugins can be uninstalled directly on the card, without entering the detail page first. */}
                  <CardTail
                    checked={p.enabled !== false}
                    onChange={(v) => void handleToggle(p.install_id, v)}
                    actions={!p.is_global && (
                      <>
                        <Button type="text" size="small" icon={<EditOutlined />}
                          title={t('编辑展示信息')} onClick={(e) => { e.stopPropagation(); openMeta(p); }} />
                        <Popconfirm title={t('确定卸载该插件？其技能与 MCP 将一并移除')}
                          okText={t('卸载')} cancelText={t('取消')} okButtonProps={{ danger: true }}
                          onConfirm={() => void handleUninstall(p.install_id, p.name)}>
                          <Button type="text" size="small" danger icon={<DeleteOutlined />}
                            title={t('卸载插件')} onClick={(e) => e.stopPropagation()} />
                        </Popconfirm>
                      </>
                    )}
                  />
                </div>
                <div className="jx-mcp-cardDesc">{stripMarkdown(p.description)}</div>
              </div>
            ))}
          </div>
        )}
      </Spin>

      {/* Display metadata edit modal (my imported/private plugins) */}
      <Modal open={!!metaTarget} title={t('编辑展示信息：{name}', { name: metaTarget?.name || '' })}
        onCancel={() => setMetaTarget(null)} onOk={() => void submitMeta()} confirmLoading={metaBusy}
        okText={t('保存')} width={440} destroyOnHidden>
        <Form form={metaForm} layout="vertical">
          <Form.Item name="icon" label={t('图标')}>
            <PluginIconPicker />
          </Form.Item>
          <Form.Item name="display_name" label={t('展示名称')}>
            <Input maxLength={60} />
          </Form.Item>
          <Form.Item name="category" label={t('分类')}>
            <Input maxLength={30} placeholder={t('如：效率工具')} />
          </Form.Item>
        </Form>
      </Modal>

      {/* Plugin marketplace modal (only openable by those with permission; modeled on the skill library's skill marketplace) */}
      <Modal open={marketOpen} title={t('插件市场')} onCancel={() => setMarketOpen(false)}
        footer={null} width={760} styles={{ body: { maxHeight: '62vh', overflow: 'auto' } }}>
        {shownMarket.length === 0 ? (
          <Empty description={t('插件市场暂无可安装的插件')} image={Empty.PRESENTED_IMAGE_SIMPLE} />
        ) : (
          <div className="jx-mcp-grid">
            {shownMarket.map((p) => (
              <div key={p.slug} className="jx-mcp-card">
                <div className="jx-mcp-cardTop">
                  <PluginIcon icon={p.icon} />
                  <div className="jx-mcp-cardNameGroup">
                    <span className="jx-mk-cardName" title={p.name}>{p.name}</span>
                    {p.category && <Tag>{p.category}</Tag>}
                  </div>
                  <Button type="primary" size="small" loading={busySlug === p.slug}
                    style={{ marginLeft: 'auto' }} onClick={() => void handleInstall(p)}>{t('安装')}</Button>
                </div>
                <div className="jx-mcp-cardDesc">{stripMarkdown(p.description)}</div>
                <div style={{ marginTop: 6, display: 'flex', gap: 6 }}>
                  <Tag color="blue">{t('技能')} {p.skills_count}</Tag>
                  {(p.required_secrets || []).length > 0 && <Tag color="orange">{t('需凭据')}</Tag>}
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>

      {/* Credentials modal */}
      <Modal open={!!secretPlugin} title={t('配置凭据：{name}', { name: secretPlugin?.name || '' })}
        onCancel={() => setSecretPlugin(null)} onOk={() => void submitSecretInstall()}
        confirmLoading={!!busySlug} okText={t('安装')} destroyOnHidden>
        <Form form={secretForm} layout="vertical">
          {(secretPlugin?.secrets || []).map((f) => (
            <Form.Item key={f.key} name={f.key} label={f.label || f.key}
              rules={f.required ? [{ required: true, message: t('请输入 {label}', { label: f.label || f.key }) }] : []}>
              <Input.Password autoComplete="off" placeholder={t('请输入 {label}', { label: f.label || f.key })} />
            </Form.Item>
          ))}
        </Form>
      </Modal>

      {/* Import report modal */}
      <Modal open={!!report} title={t('导入报告：{name}', { name: report?.name || '' })}
        onCancel={() => setReport(null)}
        footer={<Button type="primary" onClick={() => setReport(null)}>{t('知道了')}</Button>} width={560} {...COMPACT_MODAL_PROPS}>
        {report && <ImportReportView report={report.report} />}
      </Modal>
    </motion.div>
  );
}

function ImportReportView({ report }: { report: PluginImportReport }) {
  return (
    <div>
      <ReportGroup icon={<CheckCircleOutlined style={{ color: '#22c55e' }} />} title={t('已导入')}
        rows={(report.imported || []).map((x) => `${x.type === 'skill' ? t('技能') : 'MCP'}：${x.name}`)} />
      <ReportGroup icon={<WarningOutlined style={{ color: '#f59e0b' }} />} title={t('已适配（降级）')}
        rows={(report.adapted || []).map((x) => `${x.name}：${x.note || t('已装上但默认禁用')}`)} />
      <ReportGroup icon={<StopOutlined style={{ color: 'var(--color-error)' }} />} title={t('已丢弃（本平台不支持）')}
        rows={(report.dropped || []).map((x) => `${x.type}/${x.name}：${x.reason}`)} />
    </div>
  );
}

function ReportGroup({ icon, title, rows }: { icon: React.ReactNode; title: string; rows: string[] }) {
  if (rows.length === 0) return null;
  return (
    <div style={{ marginBottom: 14 }}>
      <div style={{ fontWeight: 600, marginBottom: 6, display: 'flex', alignItems: 'center', gap: 6 }}>{icon}{title}（{rows.length}）</div>
      <ul style={{ margin: 0, paddingLeft: 22, color: 'var(--color-text-secondary)', fontSize: 13, maxHeight: 200, overflowY: 'auto' }}>
        {rows.map((r, i) => <li key={i}>{r}</li>)}
      </ul>
    </div>
  );
}

import { type ReactNode, useState, useMemo, useCallback, useEffect } from 'react';
import { Button, Switch, type MenuProps, Spin, message, Form, Input, Select } from 'antd';
import { ChevronRight, LoaderCircle } from 'lucide-react';
import { t } from '../../i18n';
import type { InstalledPluginDetail, PluginMcpComponent, PluginSkillComponent } from '../../types';
import { stripMarkdown } from '../../utils/markdown';
import { PluginUpgradeCard } from '../../workbench/PluginUpgradeCard';
import { LibraryDetail, LibraryFacts, LibraryProse, ToolList } from './library';
import { type RequestTarget, getDingTalkStatus, startDingTalkLogin, pollDingTalkLogin, disconnectDingTalk, type DingTalkStatus, getLarkStatus, startLarkLogin, pollLarkLogin, disconnectLark, type LarkStatus, getYidaStatus, startYidaLogin, pollYidaLogin, disconnectYida, type YidaStatus, getLarkAppInitStatus, resetLarkAppInit, startLarkAppInit, type LarkAppInitStatus } from '../../api';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { AccountConnectPanel, ScanCard, OrganizationCard } from '../settings/AccountConnectPanel';
import { useDeviceFlowConnection, type DeviceFlowApi } from '../settings/useDeviceFlowConnection';
import { EmailConnect } from '../settings/EmailConnect';
import { usePolling } from '../../hooks/usePolling';
import { confirmAction, AskCard, confirmDanger } from '../ui';
import { LocationNote, LocationSwitch } from '../desktop/hybrid/LocationSwitch';
import { PluginAvatar } from './PluginIconPicker';
import { OAuthProgressCard } from './OAuthProgressCard';
import type { OAuthAppValues, usePluginMcpAuthorization } from './usePluginMcpAuthorization';

export type SelectedComponent = { kind: 'skill'; data: PluginSkillComponent } | { kind: 'mcp'; data: PluginMcpComponent };
type McpAuth = ReturnType<typeof usePluginMcpAuthorization>;

/** 插件里的一项技能或一个连接器。 */
export function PluginComponentDetail({ component, onBack, onToggle, mcpAuth }: {
  component: SelectedComponent; onBack: () => void; onToggle: (component: SelectedComponent, enabled: boolean) => void; mcpAuth: McpAuth;
}) {
  const { data } = component;
  const locked = component.kind === 'mcp' && component.data.locked;
  const needsLogin = component.kind === 'mcp' && mcpAuth.items.some(item => item.server_id === component.data.server_id && item.reachable && !item.authorized);
  return <LibraryDetail title={data.name} onBack={onBack} actions={!locked && <Button size="small" onClick={() => onToggle(component, !data.enabled)}>{data.enabled ? t('停用') : t('启用')}</Button>}>
    {data.description && <div>{stripMarkdown(data.description)}</div>}
    {component.kind === 'skill' ? <>
      <LibraryProse markdown={component.data.instructions} />
      <LibraryFacts items={[{ label: t('文件'), value: component.data.files.join(t('、')) }]} />
    </> : <>
      {component.data.needs_runtime ? <div>{t('缺少运行环境，无法使用')}</div> : <PluginMcpAuthorizationPanel auth={mcpAuth} serverId={component.data.server_id} />}
      {component.data.tools.length > 0 ? <ToolList tools={component.data.tools} /> : !component.data.needs_runtime && <div className="jx-libMuted">{needsLogin ? t('登录后才能看到工具') : t('还没有读到工具')}</div>}
      <LibraryFacts items={[{ label: t('连接方式'), value: component.data.transport === 'stdio' ? t('本地') : t('远程') }]} />
    </>}
  </LibraryDetail>;
}

interface PluginDetailViewProps {
  pluginDetail: InstalledPluginDetail;
  menu?: MenuProps['items'];
  openComponent: (component: SelectedComponent) => void;
  onUpgradeChanged?: () => Promise<void>;
  mcpAuth: McpAuth;
  /** 单独开关插件里的一项 */
  onToggle?: (component: SelectedComponent, enabled: boolean) => void;
  footer?: ReactNode;
  /** 刚导入时的结果 */
  children?: ReactNode;
}

export function PluginDetailView({ pluginDetail: plugin, menu, openComponent, onUpgradeChanged, mcpAuth, onToggle, footer, children }: PluginDetailViewProps) {
  const missingConfig = plugin.admin_config && !plugin.admin_config.configured ? plugin.admin_config.fields.map(field => field.label).join(t('、')) : '';
  return <LibraryDetail icon={<PluginAvatar icon={plugin.icon} name={plugin.name} size={24} />} title={plugin.name} menu={menu} footer={footer}>
    {children}
    {!plugin.is_global && <PluginUpgradeCard installId={plugin.install_id} onChanged={onUpgradeChanged} />}
    {plugin.connection && <PluginAccountConnection key={plugin.install_id} connection={plugin.connection} />}
    {plugin.mcp.some(item => item.transport !== 'stdio') && <PluginMcpAuthorizationPanel auth={mcpAuth} />}
    {missingConfig && <div>{t('需管理员配置{items}后使用', { items: missingConfig })}</div>}
    <div>{stripMarkdown(plugin.description)}</div>
    {plugin.mcp.length > 0 && <ComponentList title={t('连接器')}>
      {plugin.mcp.map(item => {
        const target: SelectedComponent = { kind: 'mcp', data: item };
        const note = item.needs_runtime && item.locked ? t('缺少运行环境') : t('{n} 个工具', { n: item.tools?.length ?? 0 });
        return <ComponentRow key={item.server_id || item.name} name={item.name} note={note} enabled={item.enabled} locked={item.locked}
          onOpen={() => openComponent(target)} onToggle={onToggle && (value => onToggle(target, value))} />;
      })}
    </ComponentList>}
    {plugin.skills.length > 0 && <ComponentList title={t('技能')}>
      {plugin.skills.map(skill => {
        const target: SelectedComponent = { kind: 'skill', data: skill };
        return <ComponentRow key={skill.skill_id || skill.name} name={skill.name} note={stripMarkdown(skill.description || '')} enabled={skill.enabled}
          onOpen={() => openComponent(target)} onToggle={onToggle && (value => onToggle(target, value))} />;
      })}
    </ComponentList>}
    <LibraryFacts items={[
      { label: t('没有导入'), value: plugin.import_report?.dropped?.length ? plugin.import_report.dropped.map(item => <div key={`${item.type}/${item.name}`}>{`${item.type}/${item.name}${t('，')}${item.reason}`}</div>) : undefined },
      { label: t('分类'), value: plugin.category }, { label: t('版本'), value: `v${plugin.version}` },
    ]} />
  </LibraryDetail>;
}

function ComponentList({ title, children }: { title: string; children: ReactNode }) {
  return <section className="jx-pluginParts"><h2>{title}</h2><ul>{children}</ul></section>;
}

/** 插件里的一项：名称和说明，右侧开关和进入详情。 */
function ComponentRow({ name, note, enabled, locked, onOpen, onToggle }: {
  name: string; note: string; enabled: boolean; locked?: boolean; onOpen: () => void; onToggle?: (enabled: boolean) => void;
}) {
  return <li>
    <button type="button" className="jx-pluginPart" aria-label={name} onClick={onOpen}>
      <strong>{name}</strong>{note && <span>{note}</span>}
    </button>
    {onToggle && !locked && <Switch size="small" checked={enabled} aria-label={enabled ? t('停用{name}', { name }) : t('启用{name}', { name })} onChange={onToggle} />}
    <button type="button" className="jx-iconBtn jx-pluginPartOpen" aria-label={t('查看{name}', { name })} onClick={onOpen}><ChevronRight /></button>
  </li>;
}

const PANELS = { dingtalk: DingTalkConnect, lark: LarkConnect, email: EmailConnect, yida: YidaConnect };

/** 插件要用的账号。桌面双模式下本机和云端各连各的。 */
function PluginAccountConnection({ connection }: { connection: string }) {
  const { isDesktop, provisionMode, localReady } = useDeploymentModeStore();
  const dual = isDesktop && provisionMode === 'dual';
  const [selected, setSelected] = useState<RequestTarget>('local');
  const target: RequestTarget = dual ? selected : isDesktop && provisionMode === 'local_only' ? 'local' : 'cloud';
  const Panel = PANELS[connection as keyof typeof PANELS];
  if (!Panel) return null;
  return <>
    {dual && <div><LocationSwitch label={t('账号连接位置')} value={target} onChange={setSelected} /></div>}
    {dual && target === 'local' && !localReady ? <LocationNote><LoaderCircle className="jx-spin" />{t('本机服务正在启动，请稍候')}</LocationNote> : <div key={target}>
      {connection === 'lark' && <LarkAppInitCard target={target} />}
      <Panel target={target} />
    </div>}
  </>;
}

interface PluginMcpAuthorizationPanelProps {
  auth: ReturnType<typeof usePluginMcpAuthorization>;
  /** 只看这一个连接器；不传就是插件的全部 */
  serverId?: string;
}

/** 插件里要登录的连接器：没登录的先登录，登录过的可以断开。 */
function PluginMcpAuthorizationPanel({ auth, serverId }: PluginMcpAuthorizationPanelProps) {
  const { flow, errors, connect, disconnect, cancel, refresh } = auth;
  const [appFor, setAppFor] = useState('');
  const [form] = Form.useForm<OAuthAppValues>();
  const items = serverId ? auth.items.filter(item => item.server_id === serverId) : auth.items;
  return <>{items.map(item => {
    const { server_id: id, name } = item;
    if (flow?.serverId === id) return <OAuthProgressCard key={id} stage={flow.url ? 'waiting_for_user' : 'starting'} url={flow.url} lastStep={t('读取工具')} cancelText={t('取消')} onCancel={cancel} />;
    if (item.authorized) return <div key={id} className="jx-connected"><i className="jx-connectedDot" aria-hidden /><span>{t('已连接')}</span>
      <Button size="small" onClick={() => confirmDanger({ title: t('断开{name}？', { name }), content: t('智能体将不能用它的工具。'), okText: t('断开'), onOk: () => disconnect(item) })}>{t('断开')}</Button></div>;
    const title = errors[id] || (item.reachable ? t('登录{name}后才能用', { name }) : t('{name} 无响应', { name }));
    const ownApp = appFor === id;
    const login = () => void connect(item, ownApp ? () => form.validateFields() : undefined, () => setAppFor(''));
    return <AskCard key={id} title={title} actions={<>
      {item.reachable || errors[id] ? <Button type="primary" size="small" onClick={login}>{t('登录{name}', { name })}</Button> : <Button size="small" onClick={refresh}>{t('重试')}</Button>}
      {ownApp ? <Button type="text" size="small" onClick={() => setAppFor('')}>{t('取消')}</Button>
        : <Button type="text" size="small" onClick={() => { form.resetFields(); setAppFor(id); }}>{t('用自己的 OAuth 应用')}</Button>}
    </>}>
      {ownApp && <Form form={form} layout="vertical" className="jx-libForm" onFinish={login}>
        <Form.Item name="client_id" label={t('客户端 ID')} rules={[{ required: true, whitespace: true, message: t('请填写客户端 ID') }]}><Input autoComplete="off" /></Form.Item>
        <Form.Item name="client_secret" label={t('客户端密钥')}><Input.Password autoComplete="new-password" /></Form.Item>
        <Form.Item name="scopes" label={t('权限范围（选填）')} className="is-full"><Select mode="tags" open={false} suffixIcon={null} tokenSeparators={[' ', ',']} /></Form.Item>
        <Form.Item label={t('回调地址')} className="is-full"><Input readOnly value={`${window.location.origin}/api/v1/mcp-market/oauth/callback`} /></Form.Item>
      </Form>}
    </AskCard>;
  })}</>;
}

function LarkAppInitCard({ target }: { target?: RequestTarget }) {
  // null：还没读到，或没有权限
  const [status, setStatus] = useState<LarkAppInitStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { setStatus(await getLarkAppInitStatus(target)); } catch { setStatus(null); }
  }, [target]);
  useEffect(() => { void load(); }, [load]);
  const pending = status?.status === 'pending';
  usePolling(load, { interval: 3000, enabled: pending });

  const run = async (action: (target?: RequestTarget) => Promise<LarkAppInitStatus>) => {
    setBusy(true);
    try { setStatus(await action(target)); }
    catch (error) { message.error(t('初始化失败：{msg}', { msg: (error as Error).message })); }
    finally { setBusy(false); }
  };

  if (!status) return null;
  if (status.configured) return <div className="jx-larkApp">
    <LibraryFacts items={[{ label: 'App ID', value: status.app_id }]} />
    <Button size="small" loading={busy} onClick={() => confirmAction({
      title: t('重新初始化飞书应用？'), content: t('所有人的飞书连接都会断开。'), okText: t('重新初始化'), okButtonProps: { danger: true }, onOk: () => run(resetLarkAppInit),
    })}>{t('重新初始化')}</Button>
  </div>;
  if (!pending) return <AskCard title={status.error ? t('飞书没有启用：{reason}', { reason: status.error }) : t('组织还没有启用飞书')} actions={
    <Button type="primary" size="small" loading={busy} onClick={() => void run(startLarkAppInit)}>{status.error ? t('重新扫码') : t('扫码启用')}</Button>} />;
  return <AskCard title={t('用管理员的飞书扫码，全组织就能连')} actions={status.verification_url && <Button size="small" href={status.verification_url} target="_blank" rel="noreferrer">{t('在浏览器中打开')}</Button>}>
    {status.qr_data_uri ? <img className="jx-larkQr" src={status.qr_data_uri} alt={t('飞书应用配置二维码')} /> : <div className="jx-libLine"><Spin size="small" />{t('正在获取二维码')}</div>}
  </AskCard>;
}

function DingTalkConnect({ target }: { target?: RequestTarget } = {}) {
  const api = useMemo<DeviceFlowApi<DingTalkStatus>>(() => ({
    getStatus: (probe) => getDingTalkStatus(probe, target),
    start: () => startDingTalkLogin(target),
    poll: () => pollDingTalkLogin(target),
    disconnect: () => disconnectDingTalk(target),
  }), [target]);
  const conn = useDeviceFlowConnection({
    api,
    messages: {
      loadFailed: t('获取钉钉连接状态失败'),
      startFailed: t('发起钉钉登录失败'),
      connected: t('钉钉账号已连接'),
      disconnected: t('已断开钉钉连接'),
      disconnectFailed: t('断开失败'),
    },
    onStarted: (s) => {
      if (s.status === 'pending' && !s.verification_url) {
        message.warning(s.last_error || t('未能获取授权链接，请重试'));
      }
    },
  });
  const { status } = conn;
  const pending = status?.status === 'pending';

  return <AccountConnectPanel name={t('钉钉')} loses={t('断开后智能体将无法处理日程、待办和审批。')} connected={status?.status === 'connected'}
    checking={!status && conn.loading}
    account={[status?.dingtalk_name, status?.corp_id].filter(Boolean).join(t('，'))} problem={status?.last_error} connecting={conn.connecting}
    onConnect={() => void conn.connect()} onDisconnect={() => void conn.disconnect()} onRefresh={() => void conn.refresh(true)}
    flow={pending && <ScanCard title={t('使用钉钉扫码')} qrAlt={t('钉钉授权二维码')} image={status.qr_data_uri} code={status.user_code}
      link={status.verification_url_complete || status.verification_url} problem={status.last_error} connecting={conn.connecting}
      onRestart={() => void conn.connect()} onCancel={() => void conn.cancel()} />} />;
}

function LarkConnect({ target }: { target?: RequestTarget } = {}) {
  const api = useMemo<DeviceFlowApi<LarkStatus>>(() => ({
    getStatus: (probe) => getLarkStatus(probe, target),
    start: () => startLarkLogin(target),
    poll: () => pollLarkLogin(target),
    disconnect: () => disconnectLark(target),
  }), [target]);
  const conn = useDeviceFlowConnection({
    api,
    messages: {
      loadFailed: t('获取飞书连接状态失败'),
      startFailed: t('发起飞书登录失败'),
      connected: t('飞书账号已连接'),
      disconnected: t('已断开飞书连接'),
      disconnectFailed: t('断开失败'),
    },
    onStarted: (s) => {
      if (s.status === 'error' && s.last_error) {
        message.warning(s.last_error);
      } else if (s.status === 'pending' && !s.verification_url && !s.qr_data_uri) {
        message.warning(s.last_error || t('未能获取授权二维码，请重试'));
      }
    },
  });
  const { status } = conn;
  const pending = status?.status === 'pending';

  return <AccountConnectPanel name={t('飞书')} loses={t('断开后智能体将无法使用文档、日历和消息。')} connected={status?.status === 'connected'}
    checking={!status && conn.loading}
    account={status?.lark_name} problem={status?.last_error} connecting={conn.connecting}
    onConnect={() => void conn.connect()} onDisconnect={() => void conn.disconnect()} onRefresh={() => void conn.refresh(true)}
    flow={pending && <ScanCard title={t('使用飞书扫码')} qrAlt={t('飞书授权二维码')} image={status.qr_data_uri} code={status.user_code}
      link={status.verification_url_complete || status.verification_url} problem={status.last_error} connecting={conn.connecting}
      onRestart={() => void conn.connect()} onCancel={() => void conn.cancel()} />} />;
}

function YidaConnect({ target }: { target?: RequestTarget } = {}) {
  const api = useMemo<DeviceFlowApi<YidaStatus, string>>(() => ({
    getStatus: (probe) => getYidaStatus(probe, target),
    start: () => startYidaLogin(target),
    poll: (corpId) => pollYidaLogin(corpId, target),
    disconnect: () => disconnectYida(target),
  }), [target]);
  const conn = useDeviceFlowConnection({
    api,
    pollInterval: 1500,
    messages: {
      loadFailed: t('获取宜搭连接状态失败'),
      startFailed: t('发起宜搭登录失败'),
      connected: t('宜搭账号已连接'),
      disconnected: t('已断开宜搭连接'),
      disconnectFailed: t('断开失败'),
    },
    // A pending response without a QR code (old backend / exceptional path) keeps the one on screen,
    // so the panel does not fall back to "Fetching login QR code…".
    mergePolled: (prev, next) => (
      next.status === 'pending' && !next.qr_data_uri && prev?.qr_data_uri
        ? { ...next, qr_data_uri: prev.qr_data_uri, qr_url: prev.qr_url }
        : next
    ),
    onStarted: (s) => {
      if (s.status === 'error') message.error(s.error || t('发起宜搭登录失败'));
    },
  });
  const { status } = conn;
  const start = () => void conn.connect(), cancel = () => void conn.cancel();
  return <AccountConnectPanel name={t('宜搭')} loses={t('断开后智能体将无法创建和修改应用。')} connected={status?.status === 'connected'}
    checking={!status && conn.loading}
    account={status?.corp_id} problem={status?.error} connecting={conn.connecting}
    onConnect={start} onDisconnect={() => void conn.disconnect()} onRefresh={() => void conn.refresh(true)}
    flow={status?.status === 'pending'
      ? <ScanCard title={t('使用钉钉扫码')} qrAlt={t('宜搭登录二维码')} image={status.qr_data_uri ?? null} problem={status.error} connecting={conn.connecting} onRestart={start} onCancel={cancel} />
      : status?.status === 'corp_selection' && <OrganizationCard organizations={status.organizations ?? []} onPick={conn.continueWith} onCancel={cancel} />} />;
}

import { useCallback, useEffect, useState } from 'react';
import { Button, Checkbox, Input, Modal, Popover, Select, Switch, message } from 'antd';
import { Copy } from 'lucide-react';
import { createApiKey, getApiUrl, listApiKeys, revealApiKey, revokeApiKey, toggleApiKey, type ApiKeyItem } from '../../api';
import { t } from '../../i18n';
import { useEditionStore } from '../../stores';
import { stablePublicOrigin, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { agentApiExamples, gatewayApiExamples, resolveAgentApiEndpoint } from '../../utils/agentApiExamples';
import { copyToClipboard } from '../../utils/clipboard';
import { formatDateKey } from '../../utils/date';
import { formatListTime } from '../../utils/listTime';
import { DEFAULT_API_KEY_EXPIRY, apiKeyExpiryOptions, expiryToDays, type ApiKeyExpiry } from '../common/apiKeyExpiry';
import { CopyButton } from '../common/CopyButton';
import { AskCard, Blank, IconButton, Page, confirmDanger } from '../ui';

async function copy(text: string) {
  if (await copyToClipboard(text)) message.success(t('已复制到剪贴板'));
  else message.warning(t('复制失败，请手动选择文本复制'));
}

function CreateKey({ gateway, open, onClose, onCreated }: {
  gateway: boolean; open: boolean; onClose: () => void; onCreated: (key: ApiKeyItem) => void;
}) {
  const [name, setName] = useState('');
  const [expiry, setExpiry] = useState<ApiKeyExpiry>(DEFAULT_API_KEY_EXPIRY);
  const [forGateway, setForGateway] = useState(false);
  const [creating, setCreating] = useState(false);
  const create = async () => {
    if (creating) return;
    setCreating(true);
    try {
      onCreated(await createApiKey(name.trim() || 'API Key', expiryToDays(expiry), gateway && forGateway));
    } catch (error) {
      message.error(t('创建失败：{msg}', { msg: (error as Error).message }));
    } finally {
      setCreating(false);
    }
  };
  // 每次打开都从默认值开始
  const reset = () => { setName(''); setExpiry(DEFAULT_API_KEY_EXPIRY); setForGateway(false); };
  return <Modal open={open} title={t('创建密钥')} width={440} centered destroyOnHidden afterOpenChange={visible => { if (!visible) reset(); }}
    okText={t('创建')} cancelText={t('取消')} cancelButtonProps={{ type: 'text' }} confirmLoading={creating}
    onOk={() => void create()} onCancel={onClose}>
    <div className="jx-setForm jx-keyCreate">
      <div className="jx-setRow"><label className="jx-setRowLabel" htmlFor="jx-keyName">{t('名称')}</label>
        <div className="jx-setRowBody"><Input id="jx-keyName" autoFocus value={name} maxLength={128} placeholder="API Key"
          onChange={event => setName(event.target.value)} onPressEnter={() => void create()} /></div></div>
      <div className="jx-setRow"><span className="jx-setRowLabel">{t('有效期')}</span>
        <div className="jx-setRowBody"><Select value={expiry} aria-label={t('有效期')} onChange={setExpiry} options={apiKeyExpiryOptions()} /></div></div>
      {gateway && <div className="jx-setRow"><span className="jx-setRowLabel" />
        <div className="jx-setRowBody jx-keyGateway">
          <Checkbox checked={forGateway} onChange={event => setForGateway(event.target.checked)}>{t('允许调用模型网关')}</Checkbox>
          {forGateway && <span className="jx-setNote">{t('持有此密钥即拥有你的全部权限')}</span>}
        </div></div>}
    </div>
  </Modal>;
}

type ExampleTarget = 'agent' | 'openai' | 'anthropic';

function Endpoints({ gateway }: { gateway: boolean }) {
  const deployment = useDeploymentModeStore();
  const [target, setTarget] = useState<ExampleTarget>('agent');
  const [language, setLanguage] = useState<'curl' | 'python'>('curl');
  const [stream, setStream] = useState(true);
  const native = resolveAgentApiEndpoint({
    origin: window.location.origin, apiBase: getApiUrl(), isDesktop: deployment.isDesktop, local: deployment.activeLocal,
    serverBase: deployment.serverBase, localBase: deployment.localBase || (deployment.activeLocal ? deployment.serverBase : ''),
  });
  const openai = `${stablePublicOrigin()}/gateway/v1`;
  const anthropic = `${stablePublicOrigin()}/gateway/anthropic`;
  const rows = [[t('智能体'), native], ...(gateway ? [[t('OpenAI 兼容'), openai], [t('Anthropic 兼容'), anthropic]] : [])];
  const shown: ExampleTarget = gateway ? target : 'agent';
  const example = shown === 'agent' ? (native ? agentApiExamples(native, stream)[language] : '')
    : gatewayApiExamples(shown === 'openai' ? openai : anthropic, shown)[language];
  const usage = <div className="jx-keyUsage">
    <p>{t('在请求头中携带 Authorization: Bearer <密钥>；Anthropic 客户端也可使用 x-api-key。')}</p>
    <p>{t('智能体接口使用 POST 方法。调用指定智能体时传入 agent_id；stream 为 true 时流式返回，为 false 时返回完整 JSON。')}</p>
    {gateway && <p>{t('兼容接口需使用已开启“允许调用模型网关”的密钥。')}</p>}
  </div>;
  return <section className="jx-keyEndpoints">
    <h2>{t('调用地址')}<Popover trigger="click" placement="bottomLeft" arrow={false} content={usage}><Button type="link" size="small">{t('调用说明')}</Button></Popover></h2>
    {rows.map(([label, url]) => <div key={label}><span>{label}</span><code>{url}</code>
      <IconButton label={t('复制')} icon={<Copy />} onClick={() => void copy(url)} /></div>)}
    {example && <div className="jx-keyExample">
      <div className="jx-setInline">
        {gateway && <Select size="small" aria-label={t('接口')} value={shown} onChange={setTarget} popupMatchSelectWidth={false}
          options={[{ value: 'agent', label: t('智能体') }, { value: 'openai', label: t('OpenAI 兼容') }, { value: 'anthropic', label: t('Anthropic 兼容') }]} />}
        <Select size="small" aria-label={t('语言')} value={language} onChange={setLanguage}
          options={[{ value: 'curl', label: 'cURL' }, { value: 'python', label: 'Python' }]} />
        {shown === 'agent' && <Select size="small" aria-label={t('响应方式')} value={stream} onChange={setStream}
          options={[{ value: true, label: t('流式') }, { value: false, label: t('一次返回') }]} />}
        <CopyButton size="small" className="jx-setPushEnd" text={example}>{t('复制')}</CopyButton>
      </div>
      <pre className="jx-keyCode">{example}</pre>
    </div>}
  </section>;
}

export function ApiKeyPanel() {
  const gateway = useEditionStore(s => s.loaded && !!s.features.model_gateway);
  const [items, setItems] = useState<ApiKeyItem[]>([]);
  const [failed, setFailed] = useState(false);
  const [created, setCreated] = useState<ApiKeyItem | null>(null);
  const [creating, setCreating] = useState(false);

  const reload = useCallback(() => listApiKeys()
    .then(next => { setItems(next); setFailed(false); })
    .catch(() => setFailed(true)), []);
  useEffect(() => { void reload(); }, [reload]);

  const toggle = async (row: ApiKeyItem, enabled: boolean) => {
    const apply = (value: boolean) => setItems(previous => previous.map(key => key.id === row.id ? { ...key, enabled: value } : key));
    apply(enabled);
    try {
      await toggleApiKey(row.id, enabled);
    } catch (error) {
      apply(!enabled);
      message.error(t('操作失败：{msg}', { msg: (error as Error).message }));
    }
  };
  // 完整密钥只在点复制时向后端取，不留在页面里
  const copyFull = async (row: ApiKeyItem) => {
    try {
      const raw = await revealApiKey(row.id);
      if (raw) await copy(raw);
      else message.warning(t('未能取回密钥明文，请撤销后新建'));
    } catch (error) {
      message.error(t('复制失败：{msg}', { msg: (error as Error).message }));
    }
  };
  const revoke = (row: ApiKeyItem) => confirmDanger({
    title: t('撤销“{name}”？', { name: row.name }), content: t('撤销后使用该密钥的程序将立即失效，且无法恢复。'), okText: t('撤销'),
    onOk: async () => {
      try {
        await revokeApiKey(row.id);
        if (created?.id === row.id) setCreated(null);
        await reload();
      } catch (error) {
        message.error(t('撤销失败：{msg}', { msg: (error as Error).message }));
      }
    },
  });

  return <Page title="API-Key" width="set" actions={<Button onClick={() => setCreating(true)}>{t('创建')}</Button>}>
    <CreateKey gateway={gateway} open={creating} onClose={() => setCreating(false)}
      onCreated={key => { setCreating(false); setCreated(key); void reload(); }} />
    {created?.api_key && <AskCard title={created.revealable ? t('密钥已创建') : t('请立即复制，关闭后将无法查看完整密钥')}>
      <div className="jx-setInline"><Input readOnly value={created.api_key} aria-label={t('完整密钥')} />
        <Button type="primary" onClick={() => void copy(created.api_key ?? '')}>{t('复制')}</Button></div>
    </AskCard>}
    {failed && <Blank error inline title={t('密钥加载失败')} onRetry={() => void reload()} />}
    {items.length > 0 && <ul className="jx-setList jx-keyList">
      {items.map(row => <li key={row.id} className={row.enabled ? 'jx-revealHost' : 'jx-revealHost is-off'}>
        <span className="jx-keyName" title={row.name}>{row.name}</span>
        <span>{row.key_prefix}…</span>
        <span className="jx-setRest" title={formatDateKey(row.expires_at)}>{row.expires_at ? t('{date} 过期', { date: formatDateKey(row.expires_at).slice(5) }) : t('不过期')}</span>
        <span className="jx-setRest">{created?.id === row.id ? t('刚刚创建') : row.last_used_at ? t('最近使用 {time}', { time: formatListTime(row.last_used_at) }) : t('未使用')}</span>
        <span className="jx-setActions">
          <span className="jx-revealSwap">
            {row.revealable && <IconButton label={t('复制完整密钥')} icon={<Copy />} onClick={() => void copyFull(row)} />}
            <Button size="small" onClick={() => revoke(row)}>{t('撤销')}</Button>
          </span>
          <Switch size="small" checked={row.enabled} aria-label={t('启用 {name}', { name: row.name })} onChange={value => void toggle(row, value)} />
        </span>
      </li>)}
    </ul>}
    <Endpoints gateway={gateway} />
  </Page>;
}

import { useCallback, useEffect, useState } from 'react';
import { Button, Checkbox, Input, Popover, Select, Switch, message } from 'antd';
import { Copy } from 'lucide-react';
import { createApiKey, getApiUrl, listApiKeys, revealApiKey, revokeApiKey, toggleApiKey, type ApiKeyItem } from '../../api';
import { t } from '../../i18n';
import { useEditionStore } from '../../stores';
import { stablePublicOrigin, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { resolveAgentApiEndpoint } from '../../utils/agentApiExamples';
import { copyToClipboard } from '../../utils/clipboard';
import { formatDateKey } from '../../utils/date';
import { formatListTime } from '../../utils/listTime';
import { DEFAULT_API_KEY_EXPIRY, apiKeyExpiryOptions, expiryToDays, type ApiKeyExpiry } from '../common/apiKeyExpiry';
import { AskCard, Blank, IconButton, Page, confirmDanger } from '../ui';

async function copy(text: string) {
  if (await copyToClipboard(text)) message.success(t('已复制到剪贴板'));
  else message.warning(t('复制失败，请手动选择文本复制'));
}

function CreateKey({ gateway, onCreated }: { gateway: boolean; onCreated: (key: ApiKeyItem) => void }) {
  const [name, setName] = useState('');
  const [expiry, setExpiry] = useState<ApiKeyExpiry>(DEFAULT_API_KEY_EXPIRY);
  const [forGateway, setForGateway] = useState(false);
  const [creating, setCreating] = useState(false);
  const create = async () => {
    setCreating(true);
    try {
      const created = await createApiKey(name.trim() || 'API Key', expiryToDays(expiry), gateway && forGateway);
      setName('');
      setForGateway(false);
      onCreated(created);
    } catch (error) {
      message.error(t('创建失败：{msg}', { msg: (error as Error).message }));
    } finally {
      setCreating(false);
    }
  };
  return <div className="jx-setForm">
    <div className="jx-setInline">
      <Input value={name} maxLength={128} placeholder={t('新密钥名称')} aria-label={t('名称')}
        onChange={event => setName(event.target.value)} onPressEnter={() => void create()} />
      <Select value={expiry} aria-label={t('有效期')} onChange={setExpiry} options={apiKeyExpiryOptions()} popupMatchSelectWidth={120} />
      {gateway && <Checkbox checked={forGateway} onChange={event => setForGateway(event.target.checked)}>{t('允许调用模型网关')}</Checkbox>}
      <Button type={name.trim() ? 'primary' : 'default'} loading={creating} onClick={() => void create()}>{t('创建')}</Button>
    </div>
    {forGateway && <span className="jx-setNote">{t('持有此密钥即拥有你的全部权限')}</span>}
  </div>;
}

function Endpoints({ gateway }: { gateway: boolean }) {
  const deployment = useDeploymentModeStore();
  const native = resolveAgentApiEndpoint({
    origin: window.location.origin, apiBase: getApiUrl(), isDesktop: deployment.isDesktop, local: deployment.activeLocal,
    serverBase: deployment.serverBase, localBase: deployment.localBase || (deployment.activeLocal ? deployment.serverBase : ''),
  });
  const rows = [[t('智能体'), native], ...(gateway ? [
    [t('OpenAI 兼容'), `${stablePublicOrigin()}/gateway/v1`], [t('Anthropic 兼容'), `${stablePublicOrigin()}/gateway/anthropic`]] : [])];
  const usage = <div className="jx-keyUsage">
    <p>{t('在请求头中携带 Authorization: Bearer <密钥>；Anthropic 客户端也可使用 x-api-key。')}</p>
    <p>{t('智能体接口使用 POST 方法。调用指定智能体时传入 agent_id；stream 为 true 时流式返回，为 false 时返回完整 JSON。')}</p>
    {gateway && <p>{t('兼容接口需使用已开启“允许调用模型网关”的密钥。')}</p>}
  </div>;
  return <section className="jx-keyEndpoints">
    <h2>{t('调用地址')}<Popover trigger="click" placement="bottomLeft" arrow={false} content={usage}><Button type="link" size="small">{t('调用说明')}</Button></Popover></h2>
    {rows.map(([label, url]) => <div key={label}><span>{label}</span><code>{url}</code>
      <IconButton label={t('复制')} icon={<Copy />} onClick={() => void copy(url)} /></div>)}
  </section>;
}

export function ApiKeyPanel() {
  const gateway = useEditionStore(s => s.loaded && !!s.features.model_gateway);
  const [items, setItems] = useState<ApiKeyItem[]>([]);
  const [failed, setFailed] = useState(false);
  const [created, setCreated] = useState<ApiKeyItem | null>(null);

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

  return <Page title="API-Key" width="set">
    <CreateKey gateway={gateway} onCreated={key => { setCreated(key); void reload(); }} />
    {created?.api_key && <AskCard title={created.revealable ? t('密钥已创建') : t('请立即复制，关闭后将无法查看完整密钥')}>
      <div className="jx-setInline"><Input readOnly value={created.api_key} aria-label={t('完整密钥')} />
        <Button type="primary" onClick={() => void copy(created.api_key ?? '')}>{t('复制')}</Button></div>
    </AskCard>}
    {failed && <Blank error inline title={t('密钥加载失败')} onRetry={() => void reload()} />}
    {items.length > 0 && <ul className="jx-setList jx-keyList">
      {items.map(row => <li key={row.id} className={row.enabled ? 'jx-revealHost' : 'jx-revealHost is-off'}>
        <Switch size="small" checked={row.enabled} aria-label={t('启用 {name}', { name: row.name })} onChange={value => void toggle(row, value)} />
        <span className="jx-keyName" title={row.name}>{row.name}</span>
        <span>{row.key_prefix}…</span>
        <span className="jx-setRest" title={formatDateKey(row.expires_at)}>{row.expires_at ? t('{date} 过期', { date: formatDateKey(row.expires_at).slice(5) }) : t('不过期')}</span>
        <span className="jx-setRest">{created?.id === row.id ? t('刚刚创建') : row.last_used_at ? t('最近使用 {time}', { time: formatListTime(row.last_used_at) }) : t('未使用')}</span>
        <span className="jx-setActions jx-revealSwap">
          {row.revealable && <IconButton label={t('复制完整密钥')} icon={<Copy />} onClick={() => void copyFull(row)} />}
          <Button size="small" onClick={() => revoke(row)}>{t('撤销')}</Button>
        </span>
      </li>)}
    </ul>}
    <Endpoints gateway={gateway} />
  </Page>;
}

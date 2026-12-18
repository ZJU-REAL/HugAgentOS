import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Input, Segmented, message } from 'antd';
import { Copy, LoaderCircle } from 'lucide-react';
import { createChannelBot, getWeixinBindStatus, listChannelAdapters, prepareChannelLocalBinding, startWeixinBind, type ChannelAdapterInfo } from '../../../api';
import { createWeixinBindingFlow } from '../../settings/weixinBindingFlow';
import { fieldLabel, isSecretField } from '../../settings/channels';
import { useDeploymentModeStore } from '../../../stores/deploymentModeStore';
import { copyToClipboard } from '../../../utils/clipboard';
import { SkeletonLines } from '../../common/LoadState';
import { BrandLogo, IconButton } from '../../ui';
import { t } from '../../../i18n';
import { errorText, type ChannelType } from '../api';
import { CHANNELS, INITIAL_WEIXIN_BINDING } from '../../../constants/channels';
import { channelInText } from './channelMeta';

const REQUIRED = ['app_id', 'app_secret'];

/** The card that binds one IM platform, in the side panel. */
export function ChannelBindingForm({ type, onBound, onCancel }: {
  type: ChannelType; onBound: (id: string) => Promise<void>; onCancel: () => void;
}) {
  const [adapter, setAdapter] = useState<ChannelAdapterInfo>();
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [creating, setCreating] = useState(false);
  const [createdId, setCreatedId] = useState<string>();
  const [webhook, setWebhook] = useState('');
  const [name, setName] = useState('');
  // Empty fields are marked only after the owner tried to go on.
  const [checked, setChecked] = useState(false);
  const [creds, setCreds] = useState<Record<string, string>>({});
  const [location, setLocation] = useState<'cloud' | 'local'>('cloud');
  const [qr, setQr] = useState(INITIAL_WEIXIN_BINDING);
  const { provisionMode, localReady } = useDeploymentModeStore();
  const mounted = useRef(false);
  const onBoundRef = useRef(onBound);
  useEffect(() => { onBoundRef.current = onBound; }, [onBound]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const flow = useMemo(() => createWeixinBindingFlow({
    start: async () => {
      const local = location === 'local' ? await prepareChannelLocalBinding() : undefined;
      return startWeixinBind(undefined, local?.binding_id);
    },
    poll: getWeixinBindStatus,
    onChange: setQr,
    onConfirmed: async id => {
      setCreatedId(id);
      try { await onBoundRef.current(id); }
      catch (exc) { if (mounted.current) setError(errorText(exc)); }
    },
  }), [location]);
  useEffect(() => () => flow.dispose(), [flow]);

  const loadAdapter = useCallback(async () => {
    setLoadError('');
    try {
      const item = (await listChannelAdapters()).find(item => item.channel_type === type);
      if (!item) throw new Error(t('渠道暂不可用'));
      if (mounted.current) setAdapter(item);
    } catch (exc) { if (mounted.current) setLoadError(errorText(exc)); }
  }, [type]);
  useEffect(() => { void loadAdapter(); }, [loadAdapter]);

  async function bind() {
    if (!createdId && REQUIRED.some(field => !creds[field]?.trim())) { setChecked(true); return; }
    setCreating(true); setError('');
    try {
      let id = createdId;
      if (!id) {
        const local = location === 'local' ? await prepareChannelLocalBinding() : undefined;
        const extra = Object.fromEntries(Object.entries(creds).filter(([key, value]) => key !== 'app_id' && key !== 'app_secret' && value.trim()).map(([key, value]) => [key, value.trim()]));
        const bot = await createChannelBot({
          channel_type: type, app_id: creds.app_id.trim(), app_secret: creds.app_secret.trim(),
          display_name: name.trim() || undefined, execution_location: location,
          local_binding_id: local?.binding_id, transport: adapter?.supports_long_conn ? 'long_conn' : 'webhook', extra,
        });
        id = bot.channel_id;
        if (!mounted.current) return;
        setCreatedId(id); setCreds({});
        if (bot.webhook_path) { setWebhook(bot.webhook_path); return; }
      }
      await onBoundRef.current(id);
    } catch (exc) { if (mounted.current) setError(errorText(exc)); }
    finally { if (mounted.current) setCreating(false); }
  }

  // WeChat has nothing to fill in, so its code is there at once.
  const scan = adapter?.bind_mode === 'qr';
  useEffect(() => { if (scan) void flow.start(); }, [scan, flow]);
  const meta = CHANNELS.find(item => item.type === type)!;
  const label = channelInText(meta);
  const qrBusy = qr.phase === 'loading' || qr.phase === 'waiting' || qr.phase === 'scanned';
  const actions = (main?: { text: string; run: () => void }) => <div className="pa-actions">
    {main && <Button type="primary" loading={creating} onClick={main.run}>{main.text}</Button>}<Button type="text" disabled={creating} onClick={onCancel}>{t('取消')}</Button></div>;
  return <div className="pa-card" role="group" aria-label={t('绑定{channel}', { channel: label })} aria-busy={creating}>
    <header><BrandLogo name={meta.logo} /><b>{t('绑定{channel}', { channel: label })}</b>
      {provisionMode === 'dual' && !createdId && <Segmented size="small" aria-label={t('运行位置')} value={location} disabled={creating || qrBusy} onChange={value => { flow.close(); setLocation(value as 'cloud' | 'local'); }}
        options={[{ value: 'cloud', label: t('云端') }, { value: 'local', label: t('本机'), disabled: !localReady }]} />}
    </header>
    {loadError ? <><span className="pa-error" role="alert">{loadError}</span><div className="pa-actions"><Button onClick={() => void loadAdapter()}>{t('重试')}</Button><Button type="text" onClick={onCancel}>{t('取消')}</Button></div></>
      : !adapter ? <><SkeletonLines rows={2} />{actions()}</>
      : webhook && createdId ? <>
        <span className="pa-muted">{t('请将此地址填写到{channel}后台', { channel: label })}</span>
        <Input readOnly aria-label={t('回调地址')} value={webhook} suffix={<IconButton label={t('复制')} icon={<Copy />} onClick={() => void copyToClipboard(webhook).then(ok => ok && message.success(t('已复制')))} />} />
        {error && <span className="pa-error" role="alert">{error}</span>}
        {actions({ text: t('填好了'), run: () => void bind() })}</>
      : createdId ? <>{error && <span className="pa-error" role="alert">{error}</span>}{actions({ text: t('继续连接'), run: () => void bind() })}</>
      : scan ? <>
        <div className="pa-scan" role="status">
          {qr.phase === 'loading' || qr.phase === 'idle' ? <LoaderCircle className="pa-spin" aria-label={t('正在获取二维码')} />
            : qr.phase === 'waiting' ? <><img src={'data:image/png;base64,' + qr.image} alt={t('微信扫码绑定')} width={180} height={180} /><span>{t('请使用微信扫码')}</span></>
            : qr.phase === 'scanned' ? <span>{t('请在手机上确认')}</span>
            : qr.phase === 'expired' ? <span>{t('二维码已过期')}</span> : <span className="pa-error">{qr.tip || error}</span>}
          {(qr.phase === 'expired' || qr.phase === 'error') && <Button size="small" onClick={() => void flow.start()}>{qr.phase === 'expired' ? t('刷新二维码') : t('重试')}</Button>}
        </div>{actions()}</>
      : <>
        {adapter.credential_fields.map(field => {
          const Component = isSecretField(field) ? Input.Password : Input;
          const missing = checked && REQUIRED.includes(field) && !creds[field]?.trim();
          return <label className="pa-field" key={field}><span>{fieldLabel(type, field)}</span>
            <Component autoComplete={isSecretField(field) ? 'new-password' : 'off'} status={missing ? 'error' : undefined} value={creds[field] || ''} disabled={creating} onChange={event => setCreds(current => ({ ...current, [field]: event.target.value }))} />
            {missing && <span className="pa-error">{t('填写 {name}', { name: fieldLabel(type, field) })}</span>}</label>;
        })}
        <label className="pa-field"><span>{t('机器人名称（可选）')}</span><Input value={name} disabled={creating} onChange={event => setName(event.target.value)} /></label>
        {error && <span className="pa-error" role="alert">{error}</span>}
        {actions({ text: adapter.supports_long_conn ? t('绑定') : t('下一步'), run: () => void bind() })}</>}
  </div>;
}

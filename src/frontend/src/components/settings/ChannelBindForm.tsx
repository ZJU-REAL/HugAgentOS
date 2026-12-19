import { useEffect, useState, useMemo } from 'react';
import { Button, Form, Input, Popover, Segmented, Spin, message } from 'antd';
import { Check } from 'lucide-react';
import { LocationSwitch, type RunLocation } from '../desktop/hybrid/LocationSwitch';
import { createChannelBot, prepareChannelLocalBinding, type ChannelAdapterInfo, type ChannelBot, type CreateChannelBotPayload, getWeixinBindStatus, startWeixinBind } from '../../api';
import { createWeixinBindingFlow, type WeixinBindingState } from './weixinBindingFlow';
import { INITIAL_WEIXIN_BINDING, BOT_CHANNELS } from '../../constants/channels';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { BrandLogo } from '../ui';
import { fieldLabel, isSecretField } from './channels';

interface BindValues { display_name?: string; transport?: 'long_conn' | 'webhook'; [field: string]: string | undefined }

const STEPS: Record<string, string> = {
  lark: t('在飞书开放平台创建企业自建应用并启用机器人能力，然后填写 App ID 和 App Secret。长连接模式无需公网地址。'),
  dingtalk: t('在钉钉开放平台创建应用并添加机器人，消息接收模式选择 Stream，然后填写 Client ID 和 Client Secret。'),
  wecom: t('在企业微信管理后台创建自建应用，绑定后将回调地址填入应用的“接收消息”设置。'),
  slack: t('在 Slack 应用后台开启 Socket Mode，订阅 message.im、message.channels 和 app_mention 事件，安装到工作区后填写凭据。'),
};

export function ChannelTiles({ adapters, value, onPick }: { adapters: ChannelAdapterInfo[]; value?: string; onPick: (channel: string) => void }) {
  return <div className="jx-channelTiles" role="group" aria-label={t('渠道')}>
    {Object.keys(BOT_CHANNELS).filter(type => adapters.some(adapter => adapter.channel_type === type)).map(type =>
      <Button key={type} aria-pressed={type === value} className={type === value ? 'is-on' : ''} onClick={() => onPick(type)}>
        <BrandLogo name={BOT_CHANNELS[type].logo} size={28} />{BOT_CHANNELS[type].label}
      </Button>)}
  </div>;
}

function WeixinScan({ agentId, location, localReady, onBound }: { agentId?: string; location: RunLocation; localReady: boolean; onBound: () => Promise<void> }) {
  const { start, phase, image, tip } = useWeixinBinding(agentId, location, localReady, onBound);
  // 选了微信就直接出码；换运行位置时重新取一张
  // eslint-disable-next-line react-hooks/exhaustive-deps -- start 每次渲染都是新的，只按位置变化重取
  useEffect(() => { void start(); }, [agentId, location, localReady]);
  const stopped = phase === 'error' || phase === 'expired';
  return <div className="jx-channelScan" role="status">
    {(phase === 'waiting' || phase === 'scanned') && <img src={`data:image/png;base64,${image}`} alt="qrcode" />}
    <span className={stopped ? 'jx-setError' : 'jx-setInline'}>
      {phase === 'loading' && <Spin size="small" />}{phase === 'scanned' && <Check />}{tip}
    </span>
    {stopped && <Button size="small" onClick={() => void start()}>{t('重试')}</Button>}
  </div>;
}

/** 绑定机器人：先点渠道，字段跟着渠道变。 */
export function ChannelBindForm({ agentId, agentName, adapters, initialChannel, onBound, onCancel }: {
  agentId?: string; agentName?: string; adapters: ChannelAdapterInfo[]; initialChannel: string;
  onBound: (bot?: ChannelBot) => Promise<void>; onCancel: () => void;
}) {
  const provisionMode = useDeploymentModeStore(s => s.provisionMode);
  const localReady = useDeploymentModeStore(s => s.localReady);
  const [channel, setChannel] = useState(initialChannel);
  const [location, setLocation] = useState<RunLocation>('cloud');
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState('');
  const [form] = Form.useForm<BindValues>();
  const adapter = adapters.find(item => item.channel_type === channel);
  const fields = adapter?.credential_fields ?? ['app_id', 'app_secret'];
  const isQr = adapter?.bind_mode === 'qr';
  const lark = channel === 'lark';
  const webhook = Form.useWatch('transport', form) === 'webhook';

  const submit = async ({ app_id, app_secret, display_name, transport, ...rest }: BindValues) => {
    if (location === 'local' && !localReady) { setProblem(t('本机服务尚未就绪，暂不可选择本机。')); return; }
    const extra = Object.fromEntries(Object.entries(rest).map(([key, value]) => [key, value?.trim() ?? '']).filter(([, value]) => value));
    setSaving(true);
    setProblem('');
    try {
      const binding = location === 'local' ? await prepareChannelLocalBinding() : undefined;
      const payload: CreateChannelBotPayload = {
        execution_location: location, local_binding_id: binding?.binding_id, channel_type: channel,
        app_id: app_id?.trim() ?? '', app_secret: app_secret?.trim() ?? '', display_name: display_name?.trim() || undefined,
        transport: lark ? transport ?? 'long_conn' : adapter?.supports_long_conn ? 'long_conn' : 'webhook',
        extra: Object.keys(extra).length ? extra : undefined, agent_id: agentId || undefined,
      };
      const bot = await createChannelBot(payload);
      message.success(t('机器人已绑定'));
      await onBound(bot);
    } catch (error) {
      setProblem((error as Error).message || t('绑定失败'));
    } finally {
      setSaving(false);
    }
  };

  const locationChoice = provisionMode === 'dual' && <Form.Item label={t('运行位置')} extra={localReady ? undefined : t('本机服务启动后可选本机')}>
    <LocationSwitch label={t('运行位置')} value={location} disabled={saving} onChange={setLocation} localDisabled={!localReady} />
  </Form.Item>;

  return <section className="jx-setCard">
    <ChannelTiles adapters={adapters} value={channel} onPick={next => { form.resetFields(); setProblem(''); setChannel(next); }} />
    <Form form={form} layout="vertical" requiredMark={false} className="jx-fieldGrid" initialValues={{ transport: 'long_conn' }} onFinish={values => void submit(values)}>
      {!isQr && <>
        {fields.map(field => <Form.Item key={`${channel}-${field}`} name={field} label={fieldLabel(channel, field)}
          rules={field === 'app_id' || field === 'app_secret' ? [{ required: true, whitespace: true, message: t('请填写 {name}', { name: fieldLabel(channel, field) }) }] : []}>
          {isSecretField(field) ? <Input.Password autoComplete="new-password" /> : <Input autoComplete="off" />}
        </Form.Item>)}
        <Form.Item name="display_name" label={t('名称（选填）')}><Input /></Form.Item>
      </>}
      {locationChoice}
      {lark && <Form.Item name="transport" label={t('接入方式')}>
        <Segmented options={[{ value: 'long_conn', label: t('长连接') }, { value: 'webhook', label: 'Webhook' }]} />
      </Form.Item>}
      {lark && webhook && <>
        <Form.Item name="encrypt_key" label={t('Encrypt Key（选填）')}><Input autoComplete="off" /></Form.Item>
        <Form.Item name="verification_token" label={t('Verification Token（选填）')}><Input autoComplete="off" /></Form.Item>
      </>}
    </Form>
    {isQr && <WeixinScan agentId={agentId} location={location} localReady={localReady} onBound={onBound} />}
    <span className="jx-setNote">{agentId ? t('群内成员均可通过此机器人使用“{name}”的能力', { name: agentName ?? '' }) : t('群内成员均可通过此机器人使用你的知识库和技能')}</span>
    {problem && <span className="jx-setError" role="alert">{problem}</span>}
    <div className="jx-setInline">
      {!isQr && <Button type="primary" loading={saving} onClick={() => form.submit()}>{t('绑定')}</Button>}
      <Button type="text" disabled={saving} onClick={onCancel}>{t('取消')}</Button>
      {STEPS[channel] && <Popover trigger="click" arrow={false} placement="bottomRight" content={<p className="jx-keyUsage">{STEPS[channel]}</p>}>
        <Button type="link" className="jx-setPushEnd">{t('接入步骤')}</Button>
      </Popover>}
    </div>
  </section>;
}

type BindingFlow = ReturnType<typeof createWeixinBindingFlow>;

function useWeixinBinding(
  agentId: string | undefined, executionLocation: 'cloud' | 'local',
  localReady: boolean, refresh: () => Promise<void>,
) {
  const [snapshot, setSnapshot] = useState<{ flow: BindingFlow | null; state: WeixinBindingState }>({
    flow: null, state: INITIAL_WEIXIN_BINDING,
  });
  const flow = useMemo(() => {
    const bindingFlow: BindingFlow = createWeixinBindingFlow({
      start: async () => {
        const binding = executionLocation === 'local' ? await prepareChannelLocalBinding() : undefined;
        return startWeixinBind(agentId, binding?.binding_id);
      },
      poll: getWeixinBindStatus,
      onChange: state => setSnapshot({ flow: bindingFlow, state }),
      onConfirmed: async () => {
        message.success(t('微信已绑定'));
        await refresh();
      },
    });
    return bindingFlow;
  }, [agentId, executionLocation, refresh]);
  useEffect(() => () => flow.dispose(), [flow]);
  const start = async () => {
    if (executionLocation === 'local' && !localReady) {
      setSnapshot({ flow, state: {
        open: true, phase: 'error', image: '', tip: t('本机服务尚未就绪，暂不可选择本机。'),
      } });
      return;
    }
    await flow.start();
  };
  // Changing agent/location invalidates the old UI immediately, before effect cleanup.
  const state = snapshot.flow === flow ? snapshot.state : INITIAL_WEIXIN_BINDING;
  return { ...state, start, close: flow.close };
}

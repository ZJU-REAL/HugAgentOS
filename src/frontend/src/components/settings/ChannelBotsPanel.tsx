import { useCallback, useEffect, useState } from 'react';
import { Button, Checkbox, Input, Switch, message } from 'antd';
import { Activity, ChevronUp, Copy, Info, RefreshCw, Trash2 } from 'lucide-react';
import {
  deleteChannelBot, listChannelAdapters, listChannelBots, testChannelBot, updateChannelBot, type ChannelAdapterInfo, type ChannelBot,
} from '../../api';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { copyToClipboard } from '../../utils/clipboard';
import { AskCard, Blank, BrandLogo, IconButton, MoreMenu, Page, confirmDanger } from '../ui';
import { ChannelBindForm, ChannelTiles } from './ChannelBindForm';
import { BOT_CHANNELS } from '../../constants/channels';
import { webhookUrl } from './channels';

const channelOf = (bot: ChannelBot) => BOT_CHANNELS[bot.channel_type] ?? { label: bot.channel_type, logo: '' };

function CallbackAddress({ bot }: { bot: ChannelBot }) {
  const url = webhookUrl(bot);
  if (!url) return null;
  const copy = async () => {
    if (await copyToClipboard(url)) message.success(t('已复制到剪贴板'));
    else message.warning(t('复制失败，请手动选择文本复制'));
  };
  return <Input readOnly value={url} aria-label={t('回调地址')} suffix={<Copy role="button" aria-label={t('复制')} onClick={() => void copy()} />} />;
}

/** 列表行的状态：停用/连接中优先，其次是运行位置（双模式才区分云端；本机离线是唯一的红字）。 */
function botState(bot: ChannelBot, dual: boolean): { text: string; error?: boolean } {
  if (!bot.enabled) return { text: t('已停用') };
  if (bot.status === 'pending') return { text: t('正在连接') };
  if (bot.execution_location === 'local') {
    return bot.device_online ? { text: [t('本机'), bot.device_name].filter(Boolean).join(t('，')) } : { text: t('本机离线'), error: true };
  }
  return { text: dual ? t('云端') : '' };
}

interface ChannelBotsPanelProps {
  /** 绑定到某个智能体（智能体页用）；不传就是设置里的「我的机器人」，消息由主智能体回复。 */
  agentId?: string;
  agentName?: string;
}

export function ChannelBotsPanel({ agentId, agentName }: ChannelBotsPanelProps = {}) {
  const [adapters, setAdapters] = useState<ChannelAdapterInfo[]>([]);
  const [bots, setBots] = useState<ChannelBot[]>();
  const [failed, setFailed] = useState(false);
  const dual = useDeploymentModeStore(s => s.provisionMode) === 'dual';
  const [binding, setBinding] = useState<string>();
  const [openId, setOpenId] = useState('');
  const [testing, setTesting] = useState('');
  const [created, setCreated] = useState<ChannelBot>();

  const refresh = useCallback(() => listChannelBots(agentId ? { agentId } : { mainOnly: true })
    .then(next => { setBots(next); setFailed(false); })
    .catch(() => setFailed(true)), [agentId]);
  useEffect(() => {
    void refresh();
    void listChannelAdapters().then(setAdapters).catch(() => undefined);
  }, [refresh]);

  const update = async (bot: ChannelBot, change: Parameters<typeof updateChannelBot>[1]) => {
    try {
      await updateChannelBot(bot.channel_id, change);
    } catch (error) {
      message.error((error as Error).message || t('操作失败'));
    }
    await refresh();
  };
  const test = async (bot: ChannelBot) => {
    setTesting(bot.channel_id);
    try {
      await testChannelBot(bot.channel_id);
      message.success(t('“{name}”连接正常', { name: bot.display_name }));
    } catch (error) {
      message.error((error as Error).message || t('测试失败'));
    }
    // 测试会改写连接状态，成功失败都要重新取
    await refresh();
    setTesting('');
  };
  const remove = (bot: ChannelBot) => confirmDanger({
    title: t('删除“{name}”？', { name: bot.display_name }), content: t('删除后群内将无法使用该机器人，已保存的凭据也会清除。'),
    onOk: async () => {
      try {
        await deleteChannelBot(bot.channel_id);
        await refresh();
      } catch (error) {
        message.error((error as Error).message || t('删除失败'));
      }
    },
  });
  const bound = async (bot?: ChannelBot) => {
    setBinding(undefined);
    setCreated(bot);
    await refresh();
  };

  const details = (bot: ChannelBot) => <section key={bot.channel_id} className="jx-setCard">
    <header><BrandLogo name={channelOf(bot).logo} size={28} /><strong>{bot.display_name}</strong>
      <Switch size="small" checked={bot.enabled} aria-label={t('启用 {name}', { name: bot.display_name })} onChange={enabled => void update(bot, { enabled })} />
      <IconButton label={t('收起')} icon={<ChevronUp />} onClick={() => setOpenId('')} /></header>
    <dl>
      <dt>{bot.channel_type === 'weixin' ? t('微信号') : 'App ID'}</dt><dd>{bot.app_id}</dd>
      <dt>{t('接入方式')}</dt><dd>{bot.transport === 'long_conn' ? t('长连接') : 'Webhook'}</dd>
      {webhookUrl(bot) && <><dt>{t('回调地址')}</dt><dd><CallbackAddress bot={bot} /></dd></>}
      <dt>{t('运行位置')}</dt>
      <dd>{bot.execution_location === 'local'
        ? <>{[t('本机'), bot.device_name].filter(Boolean).join(t('，'))}<small>{bot.device_online ? t('在线') : t('离线')}</small></> : t('云端')}</dd>
      {/* 只有平台会推送未 @ 消息的渠道才有这个选择 */}
      {adapters.some(adapter => adapter.channel_type === bot.channel_type && adapter.supports_group_observe) && <><dt>{t('群消息')}</dt>
        <dd><Checkbox checked={bot.group_listen_mode === 'observe_all'}
          onChange={event => void update(bot, { group_listen_mode: event.target.checked ? 'observe_all' : 'mention_only' })}>{t('读取未 @ 机器人的消息')}</Checkbox></dd></>}
    </dl>
    <div className="jx-setInline"><Button size="small" loading={testing === bot.channel_id} onClick={() => void test(bot)}>{t('测试连接')}</Button>
      <Button type="text" size="small" onClick={() => remove(bot)}>{t('删除')}</Button></div>
  </section>;

  const row = (bot: ChannelBot, state = botState(bot, dual)) => <li key={bot.channel_id} className={bot.enabled ? 'jx-revealHost' : 'jx-revealHost is-off'}>
    <BrandLogo name={channelOf(bot).logo} size={28} />
    <span className="jx-botName"><span title={bot.display_name}>{bot.display_name}</span><small>{channelOf(bot).label}{state.text && <>{t('，')}<span className={state.error ? 'jx-setError' : undefined}>{state.text}</span></>}</small></span>
    <Switch size="small" checked={bot.enabled} aria-label={t('启用 {name}', { name: bot.display_name })} onChange={enabled => void update(bot, { enabled })} />
    <span className="jx-setActions jx-revealSwap"><MoreMenu items={[
      { key: 'info', icon: <Info />, label: t('连接信息'), onClick: () => setOpenId(bot.channel_id) },
      { key: 'test', icon: <Activity />, label: t('测试连接'), onClick: () => void test(bot) },
      { type: 'divider' },
      { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => remove(bot) },
    ]} /></span>
  </li>;

  const broken = bots?.filter(bot => bot.enabled && bot.status === 'error') ?? [];
  const rest = bots?.filter(bot => !broken.includes(bot)) ?? [];
  const actions = !binding && <>
    <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => void refresh()} />
    {bots && bots.length > 0 && <Button onClick={() => setBinding('lark')}>{t('绑定机器人')}</Button>}
  </>;
  return <Page title={agentId ? undefined : t('我的机器人')} width="set" bare={!!agentId} actions={actions}>
    {failed && <Blank error inline title={t('加载机器人列表失败')} onRetry={() => void refresh()} />}
    {binding && <ChannelBindForm agentId={agentId} agentName={agentName} adapters={adapters} initialChannel={binding} onBound={bound} onCancel={() => setBinding(undefined)} />}
    {created && webhookUrl(created) && <AskCard title={t('请将回调地址填入{channel}后台', { channel: channelOf(created).label })}>
      <div className="jx-setInline"><CallbackAddress bot={created} /><Button type="text" onClick={() => setCreated(undefined)}>{t('已填写')}</Button></div></AskCard>}
    {broken.map(bot => openId === bot.channel_id ? details(bot) : <AskCard key={bot.channel_id}
      title={<span className="jx-setInline"><BrandLogo name={channelOf(bot).logo} size={28} />{t('{name}连接失败', { name: bot.display_name })}</span>}>
      <span className="jx-setError">{bot.last_error || t('连接已断开')}</span>
      <div className="jx-setInline"><CallbackAddress bot={bot} />
        <Button type="primary" loading={testing === bot.channel_id} onClick={() => void test(bot)}>{t('重新测试')}</Button>
        <Button type="text" onClick={() => setOpenId(bot.channel_id)}>{t('连接信息')}</Button></div>
    </AskCard>)}
    {bots?.length === 0 && !binding && <ChannelTiles adapters={adapters} onPick={setBinding} />}
    {rest.length > 0 && <ul className="jx-setList jx-botList">{rest.map(bot => openId === bot.channel_id ? <li key={bot.channel_id} className="is-open">{details(bot)}</li> : row(bot))}</ul>}
  </Page>;
}

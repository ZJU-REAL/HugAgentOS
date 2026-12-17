import { useState } from 'react';
import { Button, message } from 'antd';
import { CirclePause, RotateCw, Unlink, Users } from 'lucide-react';
import { deleteChannelBot, updateChannelBot } from '../../../api';
import { SkeletonLines } from '../../common/LoadState';
import { BrandLogo, MoreMenu, Row, confirmDanger } from '../../ui';
import { errorText, type ChannelType, type PersonalChannel, type PersonalConversation } from '../api';
import { t } from '../../../i18n';
import { ChannelAllowed } from './ChannelAllowed';
import { ChannelBindingForm } from './ChannelBindingForm';
import { CHANNELS } from '../../../constants/channels';
import { channelInText } from './channelMeta';
import { useChannels } from './useChannels';

interface ChannelListProps {
  agentName: string;
  conversations: PersonalConversation[];
  selectedChatId?: string;
  onSelectChat: (id?: string) => void;
  /** The channel being bound; set from outside when binding starts on the first-use page. */
  binding?: ChannelType;
  onBinding: (type?: ChannelType) => void;
}

/** Every IM platform, what is wrong with it first, and under each bot the conversations held there. */
export function ChannelList({ agentName, conversations, selectedChatId, onSelectChat, binding, onBinding }: ChannelListProps) {
  const { bots, setBots, problem, checkError, checking, refresh } = useChannels();
  const [access, setAccess] = useState<string>();

  if (binding) return <ChannelBindingForm key={binding} type={binding} onCancel={() => onBinding(undefined)}
    onBound={async id => { await refresh(true); onBinding(undefined); setAccess(id); }} />;
  if (!bots) return checkError ? <Row title={checkError} error end={<Button size="small" onClick={() => void refresh(true)}>{t('重试')}</Button>} /> : <SkeletonLines rows={5} />;

  async function change(action: () => Promise<unknown>) {
    try { await action(); await refresh(); } catch (exc) { message.error(errorText(exc)); }
  }
  const unbind = (bot: PersonalChannel, label: string) => confirmDanger({ title: t('解绑{channel}里的 {name}？', { channel: label, name: bot.display_name || agentName }), content: t('登录凭据将被清除，且无法恢复。'),
    okText: t('解绑'), onOk: async () => { setAccess(undefined); await change(() => deleteChannelBot(bot.channel_id)); } });

  const opened = bots.find(bot => bot.channel_id === access);
  const openedMeta = opened && CHANNELS.find(item => item.type === opened.channel_type);
  if (opened && openedMeta) return <ChannelAllowed bot={opened} siblings={bots.filter(bot => bot.channel_type === opened.channel_type)} meta={openedMeta} agentName={agentName}
    onSelect={setAccess} onBack={() => setAccess(undefined)} onChange={setBots} onRefresh={() => void refresh()} onUnbind={() => unbind(opened, channelInText(openedMeta))} />;

  const rows = CHANNELS.flatMap((meta): { meta: typeof meta; bot?: PersonalChannel; reason: string; several: boolean }[] => {
    const items = bots.filter(bot => bot.channel_type === meta.type);
    return items.length ? items.map(bot => ({ meta, bot, reason: problem(bot), several: items.length > 1 })) : [{ meta, reason: '', several: false }];
  }).sort((a, b) => Number(!!b.reason) - Number(!!a.reason));
  return <>
    {checkError && <Row title={t('状态读取失败')} detail={checkError} error end={<Button size="small" loading={checking} onClick={() => void refresh(true)}>{t('重试')}</Button>} />}
    {rows.map(({ meta, bot, reason, several }) => {
      const label = t(meta.label);
      const logo = <BrandLogo name={meta.logo} />;
      if (!bot) return <div key={meta.type} data-channel={meta.type}><Row icon={logo} title={label}
        end={<Button size="small" aria-label={t('绑定{channel}', { channel: channelInText(meta) })} onClick={() => onBinding(meta.type)}>{t('绑定')}</Button>} /></div>;
      const talks = conversations.filter(item => item.channel_id === bot.channel_id);
      const state = !bot.enabled ? t('已停用') : bot.status === 'connected' ? '' : t('正在连接');
      const fix = !bot.enabled ? <Button size="small" onClick={() => void change(() => updateChannelBot(bot.channel_id, { enabled: true }))}>{t('启用')}</Button>
        // WeChat's sign-in expires: checking again does not bring it back, a new scan does.
        : reason ? meta.type === 'weixin' ? <Button size="small" onClick={() => onBinding(meta.type)}>{t('重新绑定')}</Button>
          : <Button size="small" loading={checking} onClick={() => void refresh(true)}>{t('重试')}</Button> : undefined;
      return <div key={bot.channel_id} data-channel={meta.type}>
        <Row icon={logo} title={several && bot.display_name ? label + ' · ' + bot.display_name : label} detail={reason || state || undefined} error={!!reason}
          end={<>{fix}<MoreMenu label={t('{channel}的更多操作', { channel: label })} items={[
            { key: 'access', icon: <Users />, label: t('谁能用'), onClick: () => setAccess(bot.channel_id) },
            { key: 'refresh', icon: <RotateCw />, label: t('刷新'), onClick: () => void refresh(true) },
            ...(bot.enabled ? [{ key: 'pause', icon: <CirclePause />, label: t('停用'), onClick: () => void change(() => updateChannelBot(bot.channel_id, { enabled: false })) }] : []),
            { type: 'divider' }, { key: 'unbind', icon: <Unlink />, label: t('解绑'), onClick: () => unbind(bot, channelInText(meta)) }]} /></>} />
        {!reason && talks.map(item => <Row key={item.chat_id} className="pa-nested" title={item.title || item.preview || t('渠道会话')} selected={selectedChatId === item.chat_id} onClick={() => onSelectChat(item.chat_id)} />)}
      </div>;
    })}
  </>;
}

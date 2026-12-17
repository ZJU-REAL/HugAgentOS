import { useState } from 'react';
import { Button, Input } from 'antd';
import { ArrowLeft, RotateCw, Unlink } from 'lucide-react';
import { Blank, BrandLogo, IconButton, MoreMenu, Row, Section, confirmDanger } from '../../ui';
import { personalApi, errorText, type ChannelAccount, type PersonalChannel } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import type { CHANNELS } from '../../../constants/channels';

interface ChannelAllowedProps {
  bot: PersonalChannel;
  /** Every bot of the same platform, to switch between them. */
  siblings: PersonalChannel[];
  meta: (typeof CHANNELS)[number];
  agentName: string;
  onSelect: (id: string) => void;
  onBack: () => void;
  onChange: (bots: PersonalChannel[]) => void;
  /** Reload the bots, so a new private sender shows up. */
  onRefresh: () => void;
  onUnbind: () => void;
}

const label = (account: ChannelAccount) => account.sender_name || account.sender_id;

/** The IM accounts allowed to instruct one bot: picked from recent private senders or added by ID. */
export function ChannelAllowed({ bot, siblings, meta, agentName, onSelect, onBack, onChange, onRefresh, onUnbind }: ChannelAllowedProps) {
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const access = bot.access || { allowed: [], recent: [] };
  const channel = t(meta.label);

  async function allow(body: { key?: string; sender_id?: string }) {
    setBusy(body.key || 'typed'); setError('');
    try { onChange(await personalApi.allowChannelAccount(bot.channel_id, body)); if (!body.key) setTyped(''); }
    catch (exc) { setError(errorText(exc)); }
    finally { setBusy(''); }
  }
  const remove = (account: ChannelAccount) => confirmDanger({
    title: t('移除{who}的使用权限？', { who: label(account), name: agentName }), content: t('移除后，{who}的私聊消息不再回复，群聊消息仅作为上下文。', { who: label(account) }), okText: t('移除'),
    onOk: async () => { try { onChange(await personalApi.removeChannelAccount(bot.channel_id, account.key)); } catch (exc) { setError(errorText(exc)); } },
  });
  const add = () => { if (typed.trim()) void allow({ sender_id: typed.trim() }); };
  return <>
    <header className="pa-side-head"><IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} /><BrandLogo name={meta.logo} size={18} /><span>{t('谁能用')}</span>
      <MoreMenu items={[
        ...(siblings.length > 1 ? [{ key: 'bots', type: 'group' as const, label: t('机器人'), children: siblings.map(item => ({ key: item.channel_id, label: item.display_name || agentName, disabled: item.channel_id === bot.channel_id, onClick: () => onSelect(item.channel_id) })) }, { type: 'divider' as const }] : []),
        { key: 'refresh', icon: <RotateCw />, label: t('刷新'), onClick: onRefresh }, { key: 'unbind', icon: <Unlink />, label: t('解绑'), onClick: onUnbind }]} />
    </header>
    {!access.allowed.length && !access.recent.length && <Blank title={t('请先在{channel}中私聊 {name}', { channel, name: agentName })} action={<Button size="small" onClick={onRefresh}>{t('刷新')}</Button>} />}
    {!!access.recent.length && <Section title={t('待批准')}>{access.recent.map(account => <Row key={account.key} className="pa-account" title={label(account)} detail={account.sender_name ? account.sender_id : undefined}
      end={<>{when(account.last_at)}<Button size="small" loading={busy === account.key} onClick={() => void allow({ key: account.key })}>{t('允许')}</Button></>} />)}</Section>}
    {!!access.allowed.length && <Section title={t('已允许')}>{access.allowed.map(account => <Row key={account.key} className="pa-account" title={label(account)} detail={account.sender_name ? account.sender_id : undefined}
      actions={<Button size="small" onClick={() => remove(account)}>{t('移除')}</Button>} />)}</Section>}
    <div className="pa-inline"><Input value={typed} status={error ? 'error' : undefined} placeholder={t('{channel}账号 ID', { channel })} aria-label={t('账号 ID')} onChange={event => { setTyped(event.target.value); setError(''); }} onPressEnter={add} />
      <Button disabled={!typed.trim()} loading={busy === 'typed'} onClick={add}>{t('添加')}</Button></div>
    {error && <p className="pa-error" role="alert">{error}</p>}
  </>;
}

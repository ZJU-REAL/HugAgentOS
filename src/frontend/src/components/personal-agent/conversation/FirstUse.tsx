import { useEffect, useState, type ReactNode } from 'react';
import { Button } from 'antd';
import { CalendarClock, Laptop, Mail } from 'lucide-react';
import { BrandLogo } from '../../ui';
import { personalApi, type ChannelType } from '../api';
import { CHANNELS } from '../../../constants/channels';
import { t } from '../../../i18n';

const OFFERED: ChannelType[] = ['lark', 'dingtalk', 'wecom'];

interface FirstUseProps { emailConnected?: boolean; canLink: boolean; onEmail: () => void; onChannel: (type: ChannelType) => void; onComputer: () => void; onSchedule: () => void }

/** Before the first message: what is worth connecting, until it is connected. */
export function FirstUse({ emailConnected, canLink, onEmail, onChannel, onComputer, onSchedule }: FirstUseProps) {
  const [bound, setBound] = useState<ChannelType[]>();
  useEffect(() => { personalApi.channels().then(bots => setBound(bots.map(bot => bot.channel_type))).catch(() => setBound([])); }, []);
  if (!bound) return null;
  const item = (key: string, icon: ReactNode, label: string, action: string, onClick: () => void) =>
    <div key={key}>{icon}<span>{label}</span><Button size="small" aria-label={action + label} onClick={onClick}>{action}</Button></div>;
  return <div className="pa-first">
    {!emailConnected && item('email', <Mail />, t('邮箱'), t('绑定'), onEmail)}
    {CHANNELS.filter(meta => OFFERED.includes(meta.type) && !bound.includes(meta.type)).map(meta => item(meta.type, <BrandLogo name={meta.logo} />, t(meta.label), t('绑定'), () => onChannel(meta.type)))}
    {canLink && item('computer', <Laptop />, t('这台电脑'), t('连接'), onComputer)}
    {item('schedule', <CalendarClock />, t('定时任务'), t('新建'), onSchedule)}
  </div>;
}

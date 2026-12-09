import type { ChannelType } from '../api';
import { t } from '../../../i18n';

/** IM platforms the agent can answer in; logo names are those of BrandLogo. */
export const CHANNELS: { type: ChannelType; label: string; logo: string }[] = [
  { type: 'lark', label: '飞书', logo: 'feishu' },
  { type: 'dingtalk', label: '钉钉', logo: 'dingtalk' },
  { type: 'weixin', label: '微信', logo: 'wechat' },
  { type: 'wecom', label: '企业微信', logo: 'wecom' },
  { type: 'slack', label: 'Slack', logo: 'slack' },
];

/** A platform's name inside a Chinese sentence: Latin names are set off by a space. */
export function channelInText(meta: (typeof CHANNELS)[number]): string {
  const label = t(meta.label);
  return /^[A-Za-z]/.test(label) ? ' ' + label : label;
}

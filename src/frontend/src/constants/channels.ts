/**
 * IM 渠道（飞书、钉钉、微信、企业微信、Slack）的共享常量。
 * 渠道种类对应后端 integrations/channels/registry.py 的适配器注册表；新增渠道先改后端。
 */
import type { ChannelType } from '../components/personal-agent/api';
import { t } from '../i18n';
import type { WeixinBindingState } from '../components/settings/weixinBindingFlow';

// ── 取值词表 ──

/** 个人助手能回复的 IM 渠道，按个人助手里的显示顺序排列。`label` 是 i18n key，显示时再 t()；
 *  `logo` 是 BrandLogo 的标志名。消费方：personal-agent/PersonalAgentPanel、personal-agent/channels/ChannelAllowed、personal-agent/channels/ChannelBindingForm 等 8 个文件。 */
export const CHANNELS: { type: ChannelType; label: string; logo: string }[] = [
  { type: 'lark', label: '飞书', logo: 'feishu' },
  { type: 'dingtalk', label: '钉钉', logo: 'dingtalk' },
  { type: 'weixin', label: '微信', logo: 'wechat' },
  { type: 'wecom', label: '企业微信', logo: 'wecom' },
  { type: 'slack', label: 'Slack', logo: 'slack' },
];

/** 设置里「渠道机器人」的渠道名称和标志，键的顺序就是选择时的顺序（企业微信在微信之前，与个人助手不同）。
 *  名称和标志取自 CHANNELS，名称在这里就翻译好。消费方：settings/ChannelBindForm、settings/ChannelBotsPanel。 */
export const BOT_CHANNELS: Record<string, { label: string; logo: string }> = Object.fromEntries(
  (['lark', 'dingtalk', 'wecom', 'weixin', 'slack'] as const).map(type => {
    const { label, logo } = CHANNELS.find(channel => channel.type === type)!;
    return [type, { label: t(label), logo }];
  }),
);

/** 微信扫码绑定流程的初始状态。 消费方：hooks/useWeixinBinding、personal-agent/channels/ChannelBindingForm、settings/weixinBindingFlow。 */
export const INITIAL_WEIXIN_BINDING: WeixinBindingState = {
  open: false, phase: 'idle', image: '', tip: '',
};

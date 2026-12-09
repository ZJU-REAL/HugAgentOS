import { getApiUrl, type ChannelBot } from '../../api';
import { t } from '../../i18n';
import { stablePublicOrigin } from '../../stores/deploymentModeStore';

/** 渠道的名称和标志，顺序就是选择时的顺序。 */
export const CHANNELS: Record<string, { label: string; logo: string }> = {
  lark: { label: t('飞书'), logo: 'feishu' },
  dingtalk: { label: t('钉钉'), logo: 'dingtalk' },
  wecom: { label: t('企业微信'), logo: 'wecom' },
  weixin: { label: t('微信'), logo: 'wechat' },
  slack: { label: 'Slack', logo: 'slack' },
};

/** 各渠道自己后台里的叫法；没写的用通用名称。 */
const FIELD_LABELS: Record<string, Record<string, string>> = {
  common: { app_id: 'App ID', app_secret: 'App Secret', agent_id: 'AgentId', token: 'Token', aes_key: 'EncodingAESKey', app_token: 'App-Level Token' },
  dingtalk: { app_id: 'Client ID', app_secret: 'Client Secret' },
  wecom: { app_id: 'CorpID', app_secret: 'Secret' },
  slack: { app_secret: 'Bot Token' },
};
const SECRET_FIELDS = new Set(['app_secret', 'aes_key', 'app_token']);

export const isSecretField = (field: string) => SECRET_FIELDS.has(field);
export const fieldLabel = (channel: string, field: string) => FIELD_LABELS[channel]?.[field] ?? FIELD_LABELS.common[field] ?? field;

/** 要填到渠道后台的回调地址。 */
export function webhookUrl(bot: ChannelBot): string {
  return bot.transport === 'webhook' ? new URL(`${getApiUrl()}/v1/channels/${bot.channel_id}/webhook`, stablePublicOrigin()).href : '';
}

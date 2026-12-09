import { stablePublicOrigin } from '../../stores/deploymentModeStore';
import { t } from '../../i18n';

export function applicationMcpUrl(appId: string): string {
  return `${stablePublicOrigin()}/applications-mcp/${appId}`;
}

export const FIELD_TYPES: Record<string, string> = {
  text: t('文本'), integer: t('整数'), number: t('小数'), boolean: t('是否'), date: t('日期'), json: 'JSON',
};

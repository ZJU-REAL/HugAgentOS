import { t } from './i18n';
import type { UserAgentItem } from './stores/agentStore';

const POLICY = {
  canManage: (_agent: UserAgentItem) => false,
  scopes: [] as Array<{ value: string; label: string }>,
  scopeLabel: (_agent: UserAgentItem) => t('所有人'),
  scopePayload: (_scope: string): Partial<UserAgentItem> => ({}),
};

export const useEditionAgentPolicy = () => POLICY;

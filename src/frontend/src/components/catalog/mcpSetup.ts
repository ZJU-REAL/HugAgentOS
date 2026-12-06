import type { McpMarketItem } from '../../types';

/** 装之前要不要先问用户：有凭据要填、要登录，或管理员写了安装须知。 */
export function mcpNeedsSetup(item: McpMarketItem): boolean {
  if (item.listing_notice.install_notice) return true;
  if (item.credentials_managed_by_admin) return false;
  const methods = item.auth_config?.methods || [];
  return methods.length > 1 || methods.some(method => method.type === 'oauth2') || (item.auth_schema || []).length > 0;
}

export const systemProvided = (item: McpMarketItem) => !!item.system_provided && !item.requires_user_credentials;

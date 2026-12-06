import { normalizeMcpIconUrl } from '../../utils/iconLibrary';
import { CapabilityIcon } from './CapabilityIcon';

/** 连接器图标：能力中心和对话里的调用菜单共用。 */
export function McpIcon({ id, icon, name, size = 18 }: { id: string; icon?: string; name?: string; size?: number }) {
  return <CapabilityIcon icon={normalizeMcpIconUrl(icon)} name={name || id} size={size} fallback="link" />;
}

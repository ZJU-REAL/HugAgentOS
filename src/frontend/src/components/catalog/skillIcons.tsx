import { CapabilityIcon } from './CapabilityIcon';

/** 技能图标：配置的图片、内置图标或按名称选的彩色图标。 */
export function SkillAvatar({ icon, name, size = 40 }: { icon?: string; name?: string; size?: number }) {
  return <CapabilityIcon icon={icon} name={name} size={size} />;
}

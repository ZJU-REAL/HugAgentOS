import { t } from '../../i18n';
import { APP_ICON_LIBRARY, DEFAULT_PLUGIN_ICON, PLUGIN_ICON_LIBRARY } from '../../utils/iconLibrary';
import { CapabilityIcon } from './CapabilityIcon';
import { IconPicker } from './IconPicker';

/** 插件图标：配置的图标或标志；没有配置时用默认插件图标。 */
export function PluginAvatar({ icon, name, size = 18 }: { icon?: string | null; name?: string; size?: number }) {
  return <CapabilityIcon icon={icon || DEFAULT_PLUGIN_ICON} name={name} size={size} />;
}

const label = (path: string) => decodeURIComponent(path.slice(path.lastIndexOf('/') + 1)).replace(/\.\w+$/, '');
const choices = (icons: string[]) => icons.map(value => ({ value, label: label(value) }));
const groups = [{ label: t('插件'), choices: choices(PLUGIN_ICON_LIBRARY) }, { label: t('应用'), choices: choices(APP_ICON_LIBRARY) }];

/** 插件图标选择，可直接作为 Form.Item 的控件。 */
export function PluginIconPicker({ value, onChange }: { value?: string; onChange?: (icon: string) => void }) {
  return <IconPicker value={value} groups={groups} onChange={onChange} />;
}

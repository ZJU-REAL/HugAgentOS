import type { ReactNode, Ref } from 'react';
import { Button, Dropdown, Tooltip, type ButtonProps, type MenuProps } from 'antd';
import { EllipsisVertical } from 'lucide-react';
import { t } from '../../i18n';

interface IconButtonProps extends Omit<ButtonProps, 'type' | 'children'> { label: string; icon: ReactNode; active?: boolean; ref?: Ref<HTMLButtonElement | HTMLAnchorElement> }

/** 28px 圆形图标按钮，悬停出名称。 */
export function IconButton({ label, icon, active, className = '', ...rest }: IconButtonProps) {
  return <Tooltip title={label}>
    <Button type="text" shape="circle" aria-label={label} aria-pressed={active} icon={icon}
      className={`jx-iconBtn${active ? ' is-on' : ''} ${className}`} {...rest} />
  </Tooltip>;
}

/** 行尾或标题行的「更多」菜单。项目多于两个操作时用它，不要并排放一串按钮。 */
export function MoreMenu({ items, label = t('更多操作'), className = '' }: { items: MenuProps['items']; label?: string; className?: string }) {
  return <Dropdown trigger={['click']} placement="bottomRight" menu={{ items, onClick: ({ domEvent }) => domEvent.stopPropagation() }}>
    <Button type="text" shape="circle" className={`jx-iconBtn ${className}`} aria-label={label} icon={<EllipsisVertical />}
      onClick={event => event.stopPropagation()} />
  </Dropdown>;
}

import type { KeyboardEvent, ReactNode } from 'react';
import { Input } from 'antd';
import { Check, ChevronRight, Search } from 'lucide-react';
import { t } from '../../i18n';

/** 输入框各菜单共用的面板：方向键在各行之间移动。 */
export function Menu({ label, className = '', children }: { label: string; className?: string; children: ReactNode }) {
  const move = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0;
    if (!step) return;
    const rows = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('.jx-menuItem:not(:disabled)'));
    const next = rows[(rows.indexOf(document.activeElement as HTMLElement) + step + rows.length) % rows.length];
    if (next) { event.preventDefault(); next.focus(); }
  };
  return <div className={`jx-menu ${className}`} role="menu" aria-label={label} onKeyDown={move}>{children}</div>;
}

interface MenuItemProps {
  label: ReactNode;
  icon?: ReactNode;
  /** 右侧灰字：类别、快捷命令、时间 */
  extra?: ReactNode;
  /** 传了就是单选项，选中的右侧一个勾 */
  checked?: boolean;
  disabled?: boolean;
  more?: boolean;
  open?: boolean;
  title?: string;
  onClick: () => void;
  onHover?: () => void;
}

export function MenuItem({ label, icon, extra, checked, disabled, more, open, title, onClick, onHover }: MenuItemProps) {
  return <button type="button" className={`jx-menuItem${open ? ' is-open' : ''}`} disabled={disabled} title={title}
    role={checked === undefined ? 'menuitem' : 'menuitemradio'} aria-checked={checked}
    aria-haspopup={more ? 'menu' : undefined} onClick={onClick} onMouseEnter={onHover}>
    {icon}<span className="jx-menuItem-label">{label}</span>
    {extra && <span className="jx-menuItem-extra">{extra}</span>}
    {checked && <Check />}{more && <ChevronRight />}
  </button>;
}

export function MenuGroup({ children }: { children: ReactNode }) {
  return <div className="jx-menuGroup" role="presentation">{children}</div>;
}

export function MenuDivider() {
  return <div className="jx-menuDivider" role="separator" />;
}

export function MenuSearch({ value, onChange, placeholder = t('搜索'), autoFocus }: {
  value: string; onChange: (value: string) => void; placeholder?: string; autoFocus?: boolean;
}) {
  return <Input className="jx-menuSearch" variant="borderless" prefix={<Search />} autoFocus={autoFocus}
    value={value} placeholder={placeholder} aria-label={placeholder} onChange={(event) => onChange(event.target.value)} />;
}

import type { ButtonHTMLAttributes, ReactNode } from 'react';
import './tile.css';

interface TileGridProps {
  children: ReactNode;
  className?: string;
}

/** Card grid for entry points (App Center, Lab): each card opens one application or module. */
export function TileGrid({ children, className = '' }: TileGridProps) {
  return <div className={'jx-tileGrid ' + className}>{children}</div>;
}

interface TileProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'title'> {
  icon: ReactNode;
  title: string;
  description?: string;
  /** Short status under the description, such as where it runs. */
  meta?: ReactNode;
  /** Unread count shown on the icon. */
  count?: number;
}

export function Tile({ icon, title, description, meta, count = 0, className = '', ...rest }: TileProps) {
  return <button type="button" className={'jx-tile ' + className} title={description || title} {...rest}>
    <span className="jx-tile-icon">{icon}{count > 0 && <b>{count > 99 ? '99+' : count}</b>}</span>
    <span className="jx-tile-body">
      <span className="jx-tile-title">{title}</span>
      {description && <span className="jx-tile-desc">{description}</span>}
      {meta && <span className="jx-tile-meta">{meta}</span>}
    </span>
  </button>;
}

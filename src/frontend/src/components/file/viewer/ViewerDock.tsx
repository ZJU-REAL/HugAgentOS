import type { ReactNode, Ref } from 'react';
import { createPortal } from 'react-dom';
import { Button, type ButtonProps } from 'antd';
import { t } from '../../../i18n';
import { useViewerHost } from './ViewerContext';
import './ViewerDock.css';

/** Bottom toolbar of a file. Groups are separated by a hairline; an empty group takes no room. */
export function ViewerDock({ children, slotRef, label = t('文件工具') }: {
  children?: ReactNode;
  slotRef?: Ref<HTMLDivElement>;
  label?: string;
}) {
  return <div className="jx-dock" role="toolbar" aria-label={label}>
    {slotRef && <div className="jx-dock-slot" ref={slotRef} />}
    {children}
  </div>;
}

export function DockGroup({ children, label }: { children: ReactNode; label?: string }) {
  return <div className="jx-dock-group" role={label ? 'group' : undefined} aria-label={label}>{children}</div>;
}

/** Text button inside the dock. */
export function DockButton({ active, className = '', ...rest }: ButtonProps & { active?: boolean }) {
  return <Button type="text" size="small" aria-pressed={active} className={`jx-dock-text${active ? ' is-on' : ''} ${className}`} {...rest} />;
}

/** A viewer's own controls, placed first in the dock of whatever surface hosts it. */
export function DockSlot({ children }: { children: ReactNode }) {
  const { dock } = useViewerHost();
  return dock ? createPortal(children, dock) : null;
}

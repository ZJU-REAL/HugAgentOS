import { Badge, Tooltip } from 'antd';
import type { ModuleEntry } from './moduleNavigation';
import type { SidebarProps } from './sidebarTypes';
import { useModuleBadges } from './useModuleBadges';

export function ModuleButton({ entry, active, onSelect, expanded = false, className }: {
  entry: ModuleEntry; active: boolean; onSelect: SidebarProps['onSetPanel'];
  expanded?: boolean; className: string;
}) {
  const { meta } = entry;
  const count = useModuleBadges()[entry.id] ?? 0;
  return <Tooltip title={expanded ? undefined : meta.label} placement="right">
    <button type="button" className={className + (active ? ' active' : '')}
      aria-label={meta.label} aria-current={active ? 'page' : undefined}
      onClick={() => onSelect(meta.targetPanel)}>
      <Badge count={count} size="small"><img className={expanded ? 'jx-navItemIcon' : 'jx-miniRailIcon'} src={meta.icon} alt="" /></Badge>
      {expanded ? <span>{meta.label}</span> : <span className="jx-moduleButtonLabel" aria-hidden="true">{meta.label}</span>}
    </button>
  </Tooltip>;
}

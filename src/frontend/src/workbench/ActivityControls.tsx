import { Popover, Switch } from 'antd';
import { EllipsisVertical, Minimize2 } from 'lucide-react';
import { t } from '../i18n';
import { IconButton } from '../components/ui';
import { HostButton, HostNotice } from './ui';
import type { useActivityGrants } from './useActivityGrants';
import { type ActivityPermission } from './activityApi';
import './activity.css';
import { PERMISSION_LABELS } from '../constants/workbench';

/** What this application may do outside its own page. Each switch takes effect at once. */
export function ActivityControls({ permissions, grants, resourceId }: {
  permissions: ActivityPermission[]; grants: ReturnType<typeof useActivityGrants>; resourceId?: string;
}) {
  return <Popover trigger="click" placement="bottomRight" arrow={false} content={<section aria-label={t('应用活动权限')} className="jx-activityMenu">
    {permissions.map(permission => <label key={permission}>
      <Switch checked={grants.granted.includes(permission)} disabled={grants.disabled} onChange={on => void grants.grant(permission, on)} />{t(PERMISSION_LABELS[permission])}
    </label>)}
    {grants.error && <HostNotice tone="error">{grants.error}</HostNotice>}
    {resourceId && permissions.includes('background') && <HostButton tone="text" disabled={grants.disabled} icon={<Minimize2 />}
      onClick={() => void grants.startBackground(resourceId)}>{t('转入后台运行')}</HostButton>}
  </section>}><IconButton label={t('应用活动权限')} icon={<EllipsisVertical />} /></Popover>;
}

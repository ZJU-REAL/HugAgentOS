import { useMemo, type ReactNode } from 'react';
import { ActivityControls } from './ActivityControls';
import { createActivityExtension, type ActivityContext, activityPermissions } from './activityApi';
import { useActivityGrants } from './useActivityGrants';

/** A stable lifecycle owner supplies context. This component never chooses an install or starts a worker. */
export function ActivityWorkspace({context, declared, resourceId, render}: {
  context: ActivityContext; declared: string[]; resourceId?: string;
  render: (extension: ReturnType<typeof createActivityExtension>, controls: ReactNode) => ReactNode;
}) {
  const extension = useMemo(() => createActivityExtension(context), [context]);
  const permissions = activityPermissions(declared);
  const grants = useActivityGrants(context, permissions.length > 0);
  return <>{render(extension, permissions.length > 0 && <ActivityControls permissions={permissions} grants={grants} resourceId={resourceId} />)}</>;
}

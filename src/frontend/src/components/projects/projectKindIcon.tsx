import { createElement, type ReactElement } from 'react';
import { Cloud, Folder, Users, type LucideIcon, type LucideProps } from 'lucide-react';
import { isHybridDual } from '../../api/core';

/** CE's project kinds have no 'team', so callers compare the string. */
export const isTeamProject = (kind: string | undefined) => kind === 'team';

/**
 * In desktop local + cloud mode a project's icon says where it lives:
 * team project → Users, local folder → Folder, personal cloud project → Cloud.
 * Outside that mode the caller's own icon stays (none when it gives none).
 */
export function projectKindIcon(kind: string | undefined, fallback: LucideIcon, props?: LucideProps): ReactElement;
export function projectKindIcon(kind: string | undefined, fallback?: LucideIcon, props?: LucideProps): ReactElement | null;
export function projectKindIcon(kind: string | undefined, fallback?: LucideIcon, props?: LucideProps): ReactElement | null {
  const icon = !isHybridDual() ? fallback : isTeamProject(kind) ? Users : kind === 'local' ? Folder : Cloud;
  return icon ? createElement(icon, props) : null;
}

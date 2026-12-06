import { isHybridDual, isLocalChat, isLocalProject } from '../../../api/core';
import { useProjectStore } from '../../../stores/projectStore';
import { LocalTag } from '../hybrid/LocationSwitch';

const HOME = /^(?:\/Users\/[^/]+|\/home\/[^/]+|[A-Za-z]:[\\/]Users[\\/][^\\/]+)(?=[\\/]|$)/;

/** In local + cloud mode, marks a conversation that runs on this machine, with its folder. Cloud conversations show nothing. */
export function LocationBadge({ chatId, projectId }: { chatId: string; projectId?: string | null }) {
  const path = useProjectStore(s => (projectId && s.list.find(p => p.project_id === projectId)?.local_path) || '');
  if (!isHybridDual() || !(isLocalChat(chatId) || isLocalProject(projectId))) return null;
  return <LocalTag name={path.replace(HOME, '~') || undefined} />;
}

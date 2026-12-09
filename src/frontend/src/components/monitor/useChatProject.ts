import { useCallback, useEffect, useState } from 'react';
import { getProject } from '../../api';
import { getProjectEnvironment, type ProjectEnvironment } from '../../api/projectEnvironment';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectDetail } from '../../types';

type EnvironmentMode = ProjectEnvironment['mode'];

interface ChatProject {
  project: ProjectDetail;
  /** null when the environment is not readable for this user. */
  environment: EnvironmentMode | null;
  reloadEnvironment: () => void;
}

/** The project a chat belongs to and its environment mode, for the run monitor. */
export function useChatProject(projectId: string | undefined): ChatProject | null {
  // Keyed by project so switching chats never shows the previous project.
  const [state, setState] = useState<{ id: string; project: ProjectDetail | null; environment: EnvironmentMode | null } | null>(null);
  const [revision, setRevision] = useState(0);
  // Desktop dual mode routes a local folder project to the local backend only once the
  // project list has registered it, and that list can land after this chat opens (the
  // local plane comes up after login). Refetch when the project shows up as local, or
  // the first cloud request 404s and the environment card stays hidden.
  const listedLocal = useProjectStore((s) => !!projectId
    && s.list.some((p) => p.project_id === projectId && (p.kind as string) === 'local'));

  useEffect(() => {
    if (!projectId) return;
    let active = true;
    void Promise.all([
      getProject(projectId).catch(() => null),
      getProjectEnvironment(projectId).then((detail) => detail.config.mode).catch(() => null),
    ]).then(([project, environment]) => {
      if (active) setState({ id: projectId, project, environment });
    });
    return () => { active = false; };
  }, [projectId, revision, listedLocal]);

  const reloadEnvironment = useCallback(() => setRevision((n) => n + 1), []);
  if (!projectId || state?.id !== projectId || !state.project) return null;
  return { project: state.project, environment: state.environment, reloadEnvironment };
}

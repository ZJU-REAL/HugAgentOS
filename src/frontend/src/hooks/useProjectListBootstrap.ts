import { useEffect } from 'react';
import { useOnLocalPlaneReady } from '../stores/localReadyHub';
import { useProjectStore } from '../stores/projectStore';

/** The sidebar needs projects even when the project panel has never mounted. */
export function useProjectListBootstrap(userId?: string) {
  useEffect(() => {
    const reset = useProjectStore.getState().resetProjectList;
    reset();
    // Invalidate pending responses before the next account or an unmount.
    return reset;
  }, [userId]);

  useEffect(() => {
    if (!userId) return;
    void useProjectStore.getState().fetchProjects();
  }, [userId]);

  // Login can precede identity bridging, so the first list can miss local folders.
  // Refetch once the local plane comes up (rising edge only, debounced by the hub). This
  // is the single project-list refresh for local readiness.
  useOnLocalPlaneReady('local', () => {
    const projects = useProjectStore.getState();
    if (projects.listLoaded || projects.listLoading) void projects.fetchProjects();
  }, !!userId);
}

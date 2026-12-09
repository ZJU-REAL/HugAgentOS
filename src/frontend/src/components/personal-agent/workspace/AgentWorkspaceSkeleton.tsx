import { SkeletonLines } from '../../common/LoadState';
import { Split } from '../../ui';

/** Code-loading placeholder with the workspace's file list and viewer. */
export function AgentWorkspaceSkeleton() {
  return <Split width={244} list={<SkeletonLines rows={6} />}><SkeletonLines rows={8} /></Split>;
}

import { t } from '../../i18n';
import { SkeletonLines } from '../common/LoadState';

export function ProjectListSkeleton() {
  return <div className="jx-list jx-list--boxed jx-projectList is-loading" role="status" aria-label={t('加载中…')} aria-busy="true">
    {Array.from({ length: 6 }, (_, index) => <div className="jx-row" key={index} aria-hidden="true">
      <span className="jx-skeletonBlock" /><span className="jx-skeletonBlock" /><span className="jx-skeletonBlock" />
    </div>)}
  </div>;
}

export function ProjectsSkeleton() {
  return <div className="jx-page jx-page--page"><div className="jx-pageHead" aria-hidden="true" /><ProjectListSkeleton /></div>;
}

export function ProjectHeaderSkeleton() {
  return <section className="jx-projectHeader" role="status" aria-label={t('加载中…')} aria-busy="true">
    <div className="jx-skeletonBlock jx-projectHeader-skeleton" aria-hidden="true" />
  </section>;
}

/** 资料栏代码加载时的占位。 */
export function ProjectWorkspaceRailSkeleton() {
  return <aside className="jx-projectRail" aria-label={t('项目资料')}><div className="jx-projectRail-pane"><SkeletonLines rows={5} /></div></aside>;
}

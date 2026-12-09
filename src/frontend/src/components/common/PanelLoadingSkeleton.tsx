import { t } from '../../i18n';

/** Code-loading placeholder with the shape every module page shares: one title, then rows. */
export default function PanelLoadingSkeleton() {
  return <div className="jx-panelLoading" role="status" aria-label={t('加载中…')} aria-busy="true">
    <div className="jx-skeletonBlock" />
    {Array.from({ length: 8 }, (_, index) => <div className="jx-panelLoading-row" key={index}>
      <div className="jx-skeletonBlock" /><div className="jx-skeletonBlock" />
    </div>)}
  </div>;
}

const bars = (count: number) => Array.from({ length: count }, (_, index) => <div key={index} className="jx-skeletonBlock" />);

/** The workspace frame while the account and layout are being read. */
export function AppLoadingSkeleton() {
  return <div className="jx-appLoading" aria-hidden="true" aria-busy="true">
    <aside className="jx-appLoading-sidebar">{bars(9)}</aside>
    <main className="jx-appLoading-main"><div className="jx-appLoading-composer" /><div className="jx-appLoading-lines">{bars(3)}</div></main>
  </div>;
}

export default AppLoadingSkeleton;

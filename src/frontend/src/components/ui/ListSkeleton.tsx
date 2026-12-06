/** 列表的加载占位：一行名称加一小段时间。 */
export function ListSkeleton({ rows = 6 }: { rows?: number }) {
  return <div className="jx-listSkeleton" aria-hidden="true" aria-busy="true">
    {Array.from({ length: rows }, (_, index) => <div key={index}>
      <span className="jx-skeletonBlock" style={{ width: `${[52, 38, 62, 44, 30, 55][index % 6]}%` }} /><span className="jx-skeletonBlock" />
    </div>)}
  </div>;
}

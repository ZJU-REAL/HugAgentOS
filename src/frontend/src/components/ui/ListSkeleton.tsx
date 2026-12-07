/** 列表的加载占位：一行名称加一小段时间。 */
export function ListSkeleton({ rows = 6, boxed }: { rows?: number; /** 和 boxed 列表同形状 */ boxed?: boolean }) {
  return <div className={`jx-listSkeleton${boxed ? ' jx-list--boxed' : ''}`} aria-hidden="true" aria-busy="true">
    {Array.from({ length: rows }, (_, index) => <div key={index}>
      <span className="jx-skeletonBlock" style={{ width: `${[52, 38, 62, 44, 30, 55][index % 6]}%` }} /><span className="jx-skeletonBlock" />
    </div>)}
  </div>;
}

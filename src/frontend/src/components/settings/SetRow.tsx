import type { ReactNode } from 'react';

/** 设置里的一行：左边固定宽度的名称，内容紧跟在后面。 */
export function SetRow({ label, children }: { label: ReactNode; children: ReactNode }) {
  return <div className="jx-setRow">
    <span className="jx-setRowLabel">{label}</span>
    <div className="jx-setRowBody">{children}</div>
  </div>;
}

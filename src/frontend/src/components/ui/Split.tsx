import type { ReactNode } from 'react';

interface SplitProps {
  list: ReactNode;
  /** 右侧内容；没有时列表占满（手机上有内容就只显示内容） */
  children?: ReactNode;
  /** 左栏宽度 */
  width?: number;
}

/** 左边列表、右边内容，各自滚动。 */
export function Split({ list, children, width = 452 }: SplitProps) {
  return <div className={`jx-split${children ? ' has-detail' : ''}`} style={{ '--split-list': `${width}px` } as React.CSSProperties}>
    <div className="jx-splitList">{list}</div>
    {children && <div className="jx-splitDetail">{children}</div>}
  </div>;
}

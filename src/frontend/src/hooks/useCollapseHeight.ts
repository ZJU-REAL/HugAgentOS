import { useEffect, useRef } from 'react';

/** 与 .jx-collapse / .jx-trs-bodyWrap 的 transition 时长保持一致。 */
const COLLAPSE_MS = 240;

/**
 * 折叠区的高度过渡：量一次内容实高，在 0 ↔ 实高之间过渡（`grid-template-rows` 在部分浏览器不插值）。
 *
 * 高度直接写 DOM 而不过 state：收起要先定死当前实高、强制回流、再归零，交给 React 排不准时序。
 * 展开结束后置回 auto，之后流式追加的内容才不会被裁掉。初始高度由 CSS 的 `height: 0` 负责。
 */
export function useCollapseHeight(open: boolean) {
  const collapseRef = useRef<HTMLDivElement | null>(null);
  const mounted = useRef(false);

  useEffect(() => {
    const el = collapseRef.current;
    if (!el) return;
    // 首帧不放动画：历史消息一进来就该是它该有的样子，不重放一遍展开。
    if (!mounted.current) {
      mounted.current = true;
      el.style.height = open ? 'auto' : '0px';
      return;
    }

    if (open) {
      el.style.height = `${el.scrollHeight}px`;
      const id = window.setTimeout(() => { el.style.height = 'auto'; }, COLLAPSE_MS + 20);
      return () => window.clearTimeout(id);
    }

    el.style.height = `${el.scrollHeight}px`;
    void el.offsetHeight;   // 强制回流，让浏览器把这个起点高度认下来
    el.style.height = '0px';
  }, [open]);

  return collapseRef;
}

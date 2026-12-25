import { useSyncExternalStore } from 'react';

/**
 * 移动端断点的单一真源（与 mobile.css 的媒体查询一致），JS 里不要再裸写 matchMedia。
 *
 * 能在 CSS 里适配的都放 CSS；只有写进内联样式的值（如 framer-motion 的 animate 高度）CSS 压不住，
 * 才在 JS 侧按断点给。
 */
const MOBILE_BREAKPOINT = 960;

const QUERY = `(max-width: ${MOBILE_BREAKPOINT}px)`;

const subscribe = (onChange: () => void) => {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const mql = window.matchMedia(QUERY);
  mql.addEventListener('change', onChange);
  return () => mql.removeEventListener('change', onChange);
};

const getSnapshot = () => {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia(QUERY).matches;
};

export function useIsMobileViewport(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, () => false);
}

/**
 * 同一个断点的**非 hook** 读法，给流事件处理这类不在渲染里的代码用
 * （chatStream.ts 判断要不要自动弹 Canvas）。组件里一律用上面的 hook，
 * 别用这个——它不订阅变化，转屏后不会重渲染。
 */
export function isMobileViewport(): boolean {
  return getSnapshot();
}

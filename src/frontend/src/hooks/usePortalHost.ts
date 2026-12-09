import { useEffectEvent, useLayoutEffect, useState } from 'react';

/** 内容要放进外层页面已有的容器时，挂载后找到那个容器；dep 变了重新找。 */
export function usePortalHost(find: () => Element | null, dep?: unknown): Element | null {
  const [host, setHost] = useState<Element | null>(null);
  const locate = useEffectEvent(find);
  // 容器挂载后才能在 DOM 里找到；useLayoutEffect 保证在画出来之前放好，不会闪。
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useLayoutEffect(() => { setHost(locate()); }, [dep]);
  return host;
}

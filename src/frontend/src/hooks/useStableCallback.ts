import { useCallback, useLayoutEffect, useRef } from 'react';

/**
 * 把每次渲染都新建的回调包成身份恒定的那一个：消息气泡靠 props 身份不变才能 `memo` 掉，
 * 否则模型每吐一个字整条对话都要重渲染。最新实现存在 ref 里，调用时转发，不会读到过期闭包。
 *
 * `undefined` 原样透传：调用处把 `regenerate` / `editAndResend` 当「有没有这个能力」的开关用。
 */
export function useStableCallback<T extends (...args: never[]) => unknown>(fn: T): T;
export function useStableCallback<T extends (...args: never[]) => unknown>(
  fn: T | undefined,
): T | undefined;
export function useStableCallback<T extends (...args: never[]) => unknown>(
  fn: T | undefined,
): T | undefined {
  const latest = useRef(fn);
  useLayoutEffect(() => {
    latest.current = fn;
  });
  // 空依赖：这个包装函数从挂载到卸载都是同一个对象，转发时才去读最新实现，
  // 所以既稳定又不会读到过期闭包。
  const stable = useCallback((...args: never[]) => latest.current?.(...args), []);
  return fn ? (stable as unknown as T) : undefined;
}

export default useStableCallback;

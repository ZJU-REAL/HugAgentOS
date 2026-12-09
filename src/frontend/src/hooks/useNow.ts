import { useState } from 'react';
import { useResetOnChange } from './useResetOnChange';

/** 渲染时用的「现在」：打开时取一次，deps（通常是刚读到的数据）变了再取。 */
export function useNow(deps: readonly unknown[]): number {
  const [now, setNow] = useState(Date.now);
  useResetOnChange(deps, () => setNow(Date.now()));
  return now;
}

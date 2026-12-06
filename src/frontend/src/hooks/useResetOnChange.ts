import { useState } from 'react';

/** deps 变了就在这次渲染里重置状态，不会先画一遍旧内容。reset 只能改当前组件自己的状态。 */
export function useResetOnChange(deps: readonly unknown[], reset: () => void) {
  const [seen, setSeen] = useState(deps);
  if (deps.some((value, index) => !Object.is(value, seen[index]))) {
    setSeen(deps);
    reset();
  }
}

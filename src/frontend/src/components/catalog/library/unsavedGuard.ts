import { createContext, useContext, useEffect } from 'react';

interface DetailContextValue { close: () => void; /** 登记怎么判断内容改过，返回取消登记 */ watch: (isDirty: () => boolean) => () => void }
export const DetailContext = createContext<DetailContextValue>({ close: () => {}, watch: () => () => {} });

/** 编辑表单用：改过还没保存时，点清单里的别的项会先问一句。 */
export function useUnsavedGuard(isDirty: () => boolean) {
  const { watch } = useContext(DetailContext);
  useEffect(() => watch(isDirty));
}

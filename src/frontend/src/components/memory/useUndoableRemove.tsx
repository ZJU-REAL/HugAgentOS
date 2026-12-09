import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, message } from 'antd';
import { t } from '../../i18n';

const UNDO_SECONDS = 5;

/**
 * 删除先从界面上拿掉，几秒内可以撤销；过后、离开页面或关掉窗口时才真正删除。
 * 删除失败时条目会回来。
 */
export function useUndoableRemove(remove: (id: string) => Promise<void>) {
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const pending = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const removeRef = useRef(remove);
  useEffect(() => { removeRef.current = remove; }, [remove]);
  const show = useCallback((id: string) => setHidden(current => { const next = new Set(current); next.delete(id); return next; }), []);
  const commit = useCallback((id: string) => {
    clearTimeout(pending.current.get(id));
    if (!pending.current.delete(id)) return;
    void removeRef.current(id).catch(() => undefined).finally(() => show(id));
  }, [show]);
  useEffect(() => {
    const waiting = pending.current;
    const flush = () => [...waiting.keys()].forEach(commit);
    window.addEventListener('pagehide', flush);
    return () => { window.removeEventListener('pagehide', flush); flush(); };
  }, [commit]);

  const ask = useCallback((id: string) => {
    setHidden(current => new Set(current).add(id));
    pending.current.set(id, setTimeout(() => commit(id), UNDO_SECONDS * 1000));
    const key = 'memory-remove:' + id;
    void message.open({ key, duration: UNDO_SECONDS, content: <span className="jx-memUndo">{t('已删除')}
      <Button type="link" size="small" onClick={() => {
        clearTimeout(pending.current.get(id));
        pending.current.delete(id);
        show(id);
        message.destroy(key);
      }}>{t('撤销')}</Button></span> });
  }, [commit, show]);
  return { hidden, ask };
}

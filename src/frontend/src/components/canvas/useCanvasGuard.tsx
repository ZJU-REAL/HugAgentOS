import { useCallback, useEffect, useRef } from 'react';
import { Button } from 'antd';
import { t } from '../../i18n';
import { useCanvasStore } from '../../stores/canvasStore';
import { tabLabel } from './canvasTabPresentation';
import { useCanvasPaneId } from './useCanvasPane';
import { confirmAction } from '../ui';

/** Resolves to whether the file is now saved. */
type Save = () => Promise<boolean>;
const saves = new Map<string, Save>();

/** An open editor offers its save so that leaving it can ask “save?” instead of only “discard?”. */
export function useRegisterCanvasSave(tabId: string | null, save: Save) {
  const latest = useRef(save);
  useEffect(() => { latest.current = save; });
  useEffect(() => {
    if (!tabId) return undefined;
    const run = () => latest.current();
    saves.set(tabId, run);
    return () => { if (saves.get(tabId) === run) saves.delete(tabId); };
  }, [tabId]);
}

/** Ask before an action that unmounts unsaved edits. */
export function useCanvasGuard() {
  const pane = useCanvasPaneId();
  return useCallback((action: () => void, scope: 'pane' | 'all' = 'pane') => {
    const state = useCanvasStore.getState();
    const visible = scope === 'all' ? Object.values(state.paneTabs) : [state.paneTabs[pane]];
    const dirty = state.tabs.filter(tab => visible.includes(tab.id) && tab.kind === 'file' && tab.dirty);
    if (!dirty.length) { action(); return; }
    const leave = () => { modal.destroy(); action(); };
    const modal = confirmAction({
      title: dirty.length === 1 ? t('保存“{name}”的修改？', { name: tabLabel(dirty[0]) }) : t('保存 {n} 个文件的修改？', { n: dirty.length }),
      closable: false,
      footer: <div className="jx-canvasGuard">
        <Button type="text" onClick={() => modal.destroy()}>{t('取消')}</Button>
        <Button onClick={leave}>{t('不保存')}</Button>
        <Button type="primary" onClick={async () => {
          for (const tab of dirty) if (!await (saves.get(tab.id)?.() ?? false)) { modal.destroy(); return; }
          leave();
        }}>{t('保存')}</Button>
      </div>,
    });
  }, [pane]);
}

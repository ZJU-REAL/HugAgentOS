import { useCallback, type ReactNode, type Ref } from 'react';
import { Button, Dropdown, message } from 'antd';
import { ChevronDown, ChevronUp, Download, EllipsisVertical, Minus, MoveHorizontal, Plus, RotateCw } from 'lucide-react';
import type { CanvasArtifact } from '../../stores/canvasStore';
import { artifactOrigin, isArchiveMember } from '../../utils/artifactAccess';
import { t } from '../../i18n';
import { FileOpenControl, type FileActionPhase } from '../file/FileOpenControl';
import { DockButton, DockGroup, FileActionButton, ViewerDock } from '../file/viewer';
import { useFileDownload } from '../file/viewer/useFileDownload';
import { IconButton } from '../ui';
import { CanvasAsk } from './CanvasAsk';
import { CanvasZoomControl } from './CanvasZoomControl';
import { useCanvasPages } from './canvasDocument';
import { stepZoom, useCanvasZoomStore } from './canvasZoom';
import { useCanvasPane } from './useCanvasPane';
import { useFileLocation } from './useFileLocation';

interface CanvasFileDockProps {
  artifact: CanvasArtifact;
  revision: number;
  slotRef: Ref<HTMLDivElement>;
  /** Unsaved edits or a save in progress: another app must not open a stale copy. */
  busy: boolean;
  /** Not enough room for every control: the menu takes over zoom, page turning and download. */
  compact: boolean;
  onReload: () => void;
  /** Replaces the plain download while the open copy has unsaved edits. */
  onDownload?: () => void;
  image?: boolean;
  /** Find and outline, for formats that have them. */
  children?: ReactNode;
  /** Only while there is something to save. */
  save?: { saving: boolean; onSave: () => void };
}

export function CanvasFileDock({ artifact, revision, slotRef, busy, compact, onReload, onDownload, image, children, save }: CanvasFileDockProps) {
  const tabId = useCanvasPane(s => s.activeTabId);
  const zoomable = useCanvasZoomStore(s => !!tabId && (s.zoomableByTab[tabId] ?? 0) > 0);
  const pages = useCanvasPages(tabId);
  const location = useFileLocation(artifact, revision);
  const download = useFileDownload(artifact, onDownload);
  const local = artifactOrigin(artifact) === 'local' && !isArchiveMember(artifact);
  const announce = useCallback((phase: FileActionPhase | undefined) => {
    if (phase?.kind === 'error') message.error(phase.message);
  }, []);

  const place = location.state === 'loading' ? t('正在获取文件位置') : location.state === 'error' ? t('无法获取文件位置')
    : location.state === 'unfiled' ? t('未保存到我的空间') : location.path.replace(/[\\/][^\\/]*$/, '').replaceAll('/', ' / ');
  const menu = [
    { key: 'place', disabled: true, label: <span className="jx-canvas-place" data-file-path title={location.path || artifact.name}>{place}</span> },
    ...(location.state === 'error' ? [{ key: 'retry', icon: <RotateCw />, label: t('重新获取'), onClick: location.retry }] : []),
    ...(zoomable && tabId && compact ? [
      { key: 'in', icon: <Plus />, label: t('放大'), onClick: () => stepZoom(tabId, 1) },
      { key: 'out', icon: <Minus />, label: t('缩小'), onClick: () => stepZoom(tabId, -1) },
    ] : []),
    ...(zoomable && tabId ? [{ key: 'fit', icon: <MoveHorizontal />, label: t('适应宽度'), onClick: () => useCanvasZoomStore.getState().setZoom(tabId, 'fit') }] : []),
    { key: 'reload', icon: <RotateCw />, label: t('重新加载'), disabled: save?.saving, onClick: onReload },
    ...(compact && !local ? [{ key: 'download', icon: <Download />, label: <a {...download}>{t('下载')}</a> }] : []),
  ];

  return <div className="jx-canvas-dock">
    <CanvasAsk artifact={artifact} page={pages?.current} />
    <ViewerDock slotRef={slotRef}>
      {children && <DockGroup>{children}</DockGroup>}
      {(pages || zoomable) && <DockGroup>
        {pages && <>
          {!compact && <IconButton label={t('上一页')} icon={<ChevronUp />} disabled={pages.current <= 1} onClick={() => pages.go(pages.current - 1)} />}
          <span className="jx-canvas-page" aria-label={t('第 {page} 页，共 {total} 页', { page: pages.current, total: pages.total })}>{pages.current} / {pages.total}</span>
          {!compact && <IconButton label={t('下一页')} icon={<ChevronDown />} disabled={pages.current >= pages.total} onClick={() => pages.go(pages.current + 1)} />}
        </>}
        <CanvasZoomControl hidden={compact} expanded={image} />
      </DockGroup>}
      <DockGroup>
        {local ? <FileOpenControl file={artifact} onPath={location.nativePath} onPhase={announce} disabled={busy} dock />
          : !compact && <FileActionButton icon file={artifact} onDownload={onDownload} />}
        <Dropdown trigger={['click']} placement="topRight" menu={{ items: menu }}>
          <Button type="text" shape="circle" className="jx-iconBtn" aria-label={t('更多')} icon={<EllipsisVertical />} />
        </Dropdown>
        {save && <DockButton type="primary" className="jx-canvas-save" loading={save.saving} onClick={save.onSave}>{t('保存')}</DockButton>}
      </DockGroup>
    </ViewerDock>
  </div>;
}

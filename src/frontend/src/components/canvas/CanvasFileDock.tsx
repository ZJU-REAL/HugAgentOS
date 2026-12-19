import { useCallback, type ReactNode, type Ref, useState, useEffect } from 'react';
import { Button, Dropdown, message } from 'antd';
import { ChevronDown, ChevronUp, Download, EllipsisVertical, Minus, MoveHorizontal, Plus, RotateCw, ArrowRight } from 'lucide-react';
import { type CanvasArtifact, useCanvasStore } from '../../stores/canvasStore';
import { artifactOrigin, isArchiveMember, artifactUrl, localArtifactLocationUrl } from '../../utils/artifactAccess';
import { t } from '../../i18n';
import { FileOpenControl, type FileActionPhase } from '../file/FileOpenControl';
import { DockButton, DockGroup, FileActionButton, ViewerDock } from '../file/viewer';
import { useFileDownload } from '../file/viewer/useFileDownload';
import { IconButton } from '../ui';
import { useChatStreamingActions } from '../../hooks/chatStreamingContext';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { useChatStore } from '../../stores/chatStore';
import { fileQuote, useCanvasChatId } from './selection/canvasChat';
import { useCanvasGuard } from './useCanvasGuard';
import { CanvasZoomControl } from './CanvasZoomControl';
import { useCanvasPages } from './canvasDocument';
import { stepZoom, useCanvasZoomStore } from './canvasZoom';
import { useCanvasPane } from './useCanvasPane';
import { authFetch, unwrapData } from '../../api';
import { listSpaceRoots } from '../myspace/spaceFilesApi';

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

function CanvasAsk({ artifact, page }: { artifact: CanvasArtifact; page?: number }) {
  const [text, setText] = useState('');
  const isFullscreen = useCanvasStore(s => s.isFullscreen);
  const isMobile = useIsMobileViewport();
  const chatId = useCanvasChatId();
  const streaming = useChatStreamingActions();
  const sending = useChatStore(s => !!chatId && s.sendingChatIds.has(chatId));
  const guard = useCanvasGuard();
  if (!streaming || !chatId || !(isFullscreen || isMobile)) return null;
  const submit = () => {
    const message = text.trim();
    if (!message || sending) return;
    guard(() => {
      const locator = page ? t('第 {n} 页', { n: page }) : undefined;
      void streaming.send({ chatId, directMessage: message, invocationOverride: { quote: fileQuote(artifact, locator ? `${artifact.name} ${locator}` : artifact.name, locator) } });
      setText('');
      if (isMobile) useCanvasStore.getState().closeCanvas(); else useCanvasStore.getState().setCanvasFullscreen(false);
    }, isMobile ? 'all' : 'pane');
  };
  return <form className="jx-canvasAsk" onSubmit={event => { event.preventDefault(); submit(); }}>
    <input className="jx-canvasAsk-input" value={text} onChange={event => setText(event.target.value)} aria-label={t('输入修改要求')}
      placeholder={page && !isMobile ? t('输入本页修改要求') : t('输入修改要求')} />
    <IconButton htmlType="submit" label={t('发送')} icon={<ArrowRight />} disabled={!text.trim() || sending} className="jx-canvasAsk-send" />
  </form>;
}

function useFileLocation(file: CanvasArtifact, revision: number) {
  const [resolved, setResolved] = useState<{
    file: CanvasArtifact; revision: number; attempt: number; path: string;
    state: 'ready' | 'unfiled' | 'error';
  }>();
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt(value => value + 1), []);
  const nativePath = useCallback((path: string) => {
    setResolved({ file, revision, attempt, path, state: 'ready' });
  }, [file, revision, attempt]);
  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      if (isArchiveMember(file)) return { path: file.name };
      if (artifactOrigin(file) === 'cloud' && file.space) {
        const space = file.space;
        const root = space.name ? space : (await listSpaceRoots(controller.signal)).items.find(item => item.space_id === space.id);
        if (!root) throw new Error('Missing space');
        const base = root.kind === 'team' ? t('团队空间') : t('我的空间');
        return { path: [base, root.name, space.path].filter(Boolean).join('/') };
      }
      const local = artifactOrigin(file) === 'local';
      const url = local ? localArtifactLocationUrl(file)
        : artifactUrl({ ...file, url: '/files/' + encodeURIComponent(file.file_id) + '/location' });
      const response = await authFetch(url, { signal: controller.signal });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const result = unwrapData<{ path?: string; kind?: string; root_name?: string; relative_path?: string }>(await response.json());
      if (local) {
        if (!result.path) throw new Error('Missing native path');
        return { path: result.path };
      }
      if (result.kind === 'unfiled') return { path: file.name, unfiled: true };
      if (!result.relative_path || !['personal', 'team'].includes(result.kind || '')) throw new Error('Invalid location');
      return { path: [result.kind === 'team' ? t('团队空间') : t('我的空间'), result.root_name, result.relative_path].filter(Boolean).join('/') };
    };
    void load().then(result => {
      if (controller.signal.aborted) return;
      setResolved({ file, revision, attempt, path: result.path, state: result.unfiled ? 'unfiled' : 'ready' });
    }).catch(() => {
      if (!controller.signal.aborted) { setResolved({ file, revision, attempt, path: file.name, state: 'error' }); }
    });
    return () => controller.abort();
  }, [file, revision, attempt]);
  const current = resolved?.file === file && resolved.revision === revision && resolved.attempt === attempt ? resolved : undefined;
  return { path: current?.path || '', state: current?.state || 'loading', retry, nativePath };
}

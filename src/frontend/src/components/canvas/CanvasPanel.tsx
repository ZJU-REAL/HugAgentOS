import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { message } from 'antd';
import { overwriteFile } from '../../api';
import { t, tCtx } from '../../i18n';
import { artifactOrigin, artifactUrl, withUrlParams } from '../../utils/artifactAccess';
import { saveBlob } from '../../utils/download';
import { getFilePreviewKind } from '../../utils/filePreviewKind';
import { exceedsPreviewLimit, formatPreviewBytes, getPreviewLimitBytes } from '../../utils/filePreviewSafety';
import { ArchiveBrowser } from '../file/ArchiveBrowser';
import { FilePreviewBody } from '../file/FilePreviewPane';
import { MediaPlayer } from '../file/MediaPlayer';
import { ViewerContext, ViewerMessage } from '../file/viewer';
import { uploadSpaceFile } from '../myspace/spaceFilesApi';
import { CanvasFileDock } from './CanvasFileDock';
import { CanvasFrame } from './CanvasFrame';
import { useCanvasZoomTarget } from './canvasZoom';
import { CanvasFind } from './find/CanvasFind';
import { CanvasOutline } from './outline/CanvasOutline';
import { DocxRenderer } from './renderers/DocxRenderer';
import { PdfRenderer, OfficeRenderer } from './renderers/PdfRenderer';
import { ImageRenderer } from './renderers/ImageRenderer';
import { TextRenderer, MarkdownRenderer } from './renderers/TextRenderers';
import { HtmlRenderer } from './renderers/HtmlRenderer';
import type { CanvasArtifact } from '../../stores/canvasStore';
import { useSelectionToolbar, type SelectionAction, type SelectionCompose, type SelectionSnapshot } from '../common/selection/useSelectionToolbar';
import { fileQuote, quoteIntoChat, useCanvasChatId } from './selection/canvasChat';
import { headingLevel } from './outline/domOutline';
import { HEADING_CANDIDATES } from '../../constants/chat';
import { FileTextPanel, type FileTextHandle, type FileTextState } from './text/FileTextPanel';
import { UniverSpreadsheet, type UniverSpreadsheetHandle } from './sheet/UniverSpreadsheet';
import { useCanvasGuard, useRegisterCanvasSave } from './useCanvasGuard';
import { useCanvasPane, useCanvasPaneId } from './useCanvasPane';
import { LOCAL_TARGET_HEADER } from '../../constants/routes';

/** Below this the dock keeps only what reading needs; the rest moves into its menu. */
const COMPACT_WIDTH = 500;
const COMPACT_SHEET_WIDTH = 740;

const FINDABLE = ['pdf', 'office', 'docx', 'markdown', 'text', 'json', 'csv'];
const OUTLINED = ['pdf', 'office', 'docx', 'markdown'];
const TEXT_KINDS = ['text', 'json', 'csv', 'markdown', 'html'];

export function CanvasPanel() {
  const paneId = useCanvasPaneId();
  const { activePane, activeView, artifact, updateArtifact, openSeq, activeTabId, setTabDirty, reloadTab } = useCanvasPane();
  const guardDirty = useCanvasGuard();
  const cardRef = useRef<HTMLDivElement>(null);
  const [dockSlot, setDockSlot] = useState<HTMLDivElement | null>(null);
  const [compact, setCompact] = useState(false);

  const textRef = useRef<FileTextHandle>(null);
  const [textState, setTextState] = useState<FileTextState>({ canEdit: false, dirty: false, saving: false });
  const univerRef = useRef<UniverSpreadsheetHandle>(null);
  const [sheetDirty, setSheetDirty] = useState(false);
  // 表格还在加载时 Univer 实例尚未建好，exportXlsx 只会抛 "Univer not initialised"，
  // 保存按钮必须等它就绪才可点。
  const [sheetReady, setSheetReady] = useState(false);
  const [sheetSaving, setSheetSaving] = useState(false);
  const sheetSavingRef = useRef(false);

  const kind = artifact ? getFilePreviewKind(artifact) : 'unknown';
  const limitBytes = getPreviewLimitBytes(kind);
  const tooLarge = exceedsPreviewLimit(artifact?.size, limitBytes);
  const isSheet = kind === 'xlsx';
  const sheetWritable = isSheet && !tooLarge && artifact?.space?.writable !== false;
  // Read-only text and markdown previews scale through the body's --canvas-zoom
  // (see canvas.css); the editors and the too-large fallback ignore it.
  const cssZoomed = ['text', 'json', 'csv', 'markdown'].includes(kind) && !textState.canEdit && !tooLarge;
  const { zoom: cssZoom } = useCanvasZoomTarget(cssZoomed);
  const selection = useCanvasSelection(artifact);

  useLayoutEffect(() => {
    const card = cardRef.current;
    if (!card) return;
    const observer = new ResizeObserver(() => setCompact(card.clientWidth < (isSheet ? COMPACT_SHEET_WIDTH : COMPACT_WIDTH)));
    observer.observe(card);
    return () => observer.disconnect();
  }, [isSheet]);

  // Reset when a new file is opened (openSeq changes on every openCanvas call)
  useEffect(() => { setSheetDirty(false); }, [openSeq]);

  // 未保存状态提给 store：页签栏在关闭页签 / 切页签 / 收起面板前据此确认，
  // 因为这三条路径都会把本面板连同编辑缓冲一起卸载。
  useEffect(() => {
    if (activeTabId && isSheet) setTabDirty(activeTabId, sheetDirty);
  }, [activeTabId, isSheet, setTabDirty, sheetDirty]);

  const saveSheet = async (): Promise<boolean> => {
    if (!univerRef.current || !artifact || !sheetWritable || sheetSavingRef.current) return false;
    if (!sheetReady) {
      message.warning(t('表格加载中，请稍后保存'));
      return false;
    }
    try {
      sheetSavingRef.current = true;
      setSheetSaving(true);
      const exported = await univerRef.current.exportXlsx();
      const file = new File([exported], artifact.name, { type: exported.type });
      // Overwrite in-place — same file_id, same URL, content updated on server
      const result = artifact.space
        ? (await uploadSpaceFile(artifact.space.id, artifact.space.path, file), { size: file.size })
        : await overwriteFile(artifact.file_id, file, artifactOrigin(artifact) === 'local' ? { [LOCAL_TARGET_HEADER]: 'local' } : {});
      updateArtifact({ size: result.size });
      setSheetDirty(false);
      univerRef.current?.resetDirty();
      return true;
    } catch (error: unknown) {
      message.error(error instanceof Error ? error.message : t('保存失败'));
      return false;
    } finally {
      sheetSavingRef.current = false;
      setSheetSaving(false);
    }
  };
  const save = () => (isSheet ? saveSheet() : textRef.current?.save() ?? Promise.resolve(false));
  useRegisterCanvasSave(activeTabId, save);

  // Ctrl/⌘ S saves the spreadsheet instead of the web page; text editors take the key themselves.
  useEffect(() => {
    if (activeView !== 'file' || activePane !== paneId) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 's') return;
      event.preventDefault();
      event.stopPropagation();
      if (isSheet) void saveSheet();
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  });

  const reload = useCallback(() => { guardDirty(() => { if (activeTabId) reloadTab(activeTabId); }); }, [activeTabId, guardDirty, reloadTab]);
  const host = useMemo(() => ({ dock: dockSlot, file: artifact ?? undefined, reload, compact }), [dockSlot, artifact, reload, compact]);

  if (activeView !== 'file' || !artifact) return null;

  const fileUrl = artifactUrl(artifact, { params: { v: String(openSeq) } });
  const maxBytes = limitBytes ?? Number.MAX_SAFE_INTEGER;
  const editsText = !tooLarge && TEXT_KINDS.includes(kind)
    && (!!artifact.space || (!artifact.file_id.startsWith('lpf_') && artifact.url.startsWith('/files/')));

  // An edited spreadsheet downloads as it is on screen, not as it was last saved.
  const exportSheet = async () => {
    try {
      const file = await univerRef.current?.exportXlsx();
      if (file) saveBlob(file, artifact.name);
    } catch {
      message.error(t('导出失败'));
    }
  };

  const renderContent = (revision?: string): ReactNode => {
    const textUrl = revision ? withUrlParams(fileUrl, { v: revision }) : fileUrl;
    if (!fileUrl) return <ViewerMessage text={t('缺少下载地址')} reload download={false} />;
    if (tooLarge && limitBytes !== null) return <ViewerMessage text={t('文件大小 {size}，超过 {limit}，不支持在线预览', {
      size: formatPreviewBytes(artifact.size || 0), limit: formatPreviewBytes(limitBytes),
    })} />;
    switch (kind) {
      case 'archive': return <ArchiveBrowser key={activeTabId + ':' + openSeq} file={artifact} renderMember={item => <FilePreviewBody item={item} />} />;
      case 'docx': return <DocxRenderer url={fileUrl} maxBytes={maxBytes} />;
      case 'xlsx': return <UniverSpreadsheet ref={univerRef} url={fileUrl} fileName={artifact.name} readOnly={!sheetWritable}
        maxBytes={maxBytes} onDirty={setSheetDirty} onReadyChange={setSheetReady} />;
      case 'pdf': return <PdfRenderer url={fileUrl} maxBytes={maxBytes} />;
      // Legacy .doc, PPT(X), OpenDocument: the server converts to PDF.
      case 'office': return <OfficeRenderer url={artifactUrl(artifact, { preview: true, params: { format: 'pdf' } })} maxBytes={maxBytes} />;
      case 'image': return <ImageRenderer url={fileUrl} name={artifact.name} />;
      // inline: My Space only types the response (and allows playback) when asked to.
      case 'video':
      case 'audio': return <MediaPlayer kind={kind} src={withUrlParams(fileUrl, { inline: '1' })} name={artifact.name} />;
      case 'json':
      case 'csv':
      case 'text': return <TextRenderer url={textUrl} name={artifact.name} maxBytes={maxBytes} />;
      case 'markdown': return <MarkdownRenderer url={textUrl} maxBytes={maxBytes} />;
      case 'html': return <HtmlRenderer url={fileUrl} version={revision || `${openSeq}-${artifact.size ?? 0}`} maxBytes={maxBytes} />;
      default: return <ViewerMessage text={t('不能预览这种格式')} />;
    }
  };

  const dirty = isSheet ? sheetDirty : textState.dirty;
  const saving = isSheet ? sheetSaving : textState.saving;
  return <CanvasFrame cardRef={cardRef} className={`jx-canvas--${kind}`}>
    <ViewerContext value={host}>
      <div className="jx-canvas-body" key={activeTabId + ':' + openSeq} ref={selection.ref}
        style={cssZoomed && cssZoom !== 'fit' ? { '--canvas-zoom': cssZoom } as CSSProperties : undefined}>
        {editsText
          ? <FileTextPanel ref={textRef} onStateChange={setTextState} key={`${activeTabId}-${openSeq}`} artifact={artifact} preview={renderContent} />
          : renderContent()}
      </div>
      <CanvasFileDock artifact={artifact} revision={openSeq} slotRef={setDockSlot} compact={compact} image={kind === 'image'}
        busy={dirty || saving} onReload={reload} onDownload={isSheet && sheetDirty ? () => { void exportSheet(); } : undefined}
        save={dirty || saving ? { saving, onSave: () => { void save(); } } : undefined}>
        {!tooLarge && OUTLINED.includes(kind) && <CanvasOutline />}
        {!tooLarge && FINDABLE.includes(kind) && <CanvasFind />}
      </CanvasFileDock>
    </ViewerContext>
    {selection.toolbar}
  </CanvasFrame>;
}

function useCanvasSelection(artifact: CanvasArtifact | null) {
  const chatId = useCanvasChatId();
  const fileId = artifact?.file_id;
  const name = artifact?.name ?? '';
  const { actions, compose } = useMemo<{ actions: SelectionAction[]; compose?: SelectionCompose }>(() => {
    if (!chatId || !fileId) return { actions: [] };
    const quote = ({ text, range, container }: SelectionSnapshot, prompt?: string) => {
      quoteIntoChat(chatId, fileQuote({ file_id: fileId, name }, text, describeSelectionLocation(container, range)), prompt);
    };
    const quick = (key: string, label: string, prompt: string): SelectionAction => ({ key, label, icon: null, run: (selection) => quote(selection, prompt) });
    return {
      actions: [
        quick('explain', t('解释'), t('解释这段内容')),
        quick('translate', tCtx('selection', '翻译'), t('翻译这段内容：中文译成英文，其他语言译成中文')),
        quick('rewrite', t('改写'), t('改写这段内容，让表达更清晰流畅')),
      ],
      compose: { onSubmit: (selection, request) => quote(selection, request || undefined) },
    };
  }, [chatId, fileId, name]);
  return useSelectionToolbar({ actions, compose });
}

const MAX_HEADING_CHARS = 60;

function precedes(node: Node, point: Node) {
  return node === point || node.contains(point)
    || !!(node.compareDocumentPosition(point) & Node.DOCUMENT_POSITION_FOLLOWING);
}

function headingBefore(container: HTMLElement, point: Node): string | null {
  let nearest: Element | null = null;
  for (const heading of container.querySelectorAll(HEADING_CANDIDATES)) {
    if (!precedes(heading, point)) break;
    if (headingLevel(heading) === null) continue;
    nearest = heading;
  }
  const text = nearest?.textContent?.replace(/\s+/g, ' ').trim();
  if (!text) return null;
  return text.length > MAX_HEADING_CHARS ? `${text.slice(0, MAX_HEADING_CHARS)}…` : text;
}

/**
 * Where in the file a selection sits, as the model and the user should read it:
 * "第 3 页 · 2.1 系统架构". The page comes from the pdf.js page's `data-page`,
 * the heading is the nearest one before the selection. Null when neither exists.
 */
function describeSelectionLocation(container: HTMLElement, range: Range): string | null {
  const start = range.startContainer;
  const element = start instanceof Element ? start : start.parentElement;
  const page = element?.closest<HTMLElement>('.jx-pdfPage[data-page]')?.dataset.page;
  const parts = [
    page ? t('第 {n} 页', { n: page }) : null,
    headingBefore(container, start),
  ].filter(Boolean);
  return parts.length ? parts.join(' · ') : null;
}

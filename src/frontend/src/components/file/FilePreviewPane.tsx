import { useMemo, useState } from 'react';
import type { ResourceItem } from '../../types';
import { t } from '../../i18n';
import { exceedsPreviewLimit, formatPreviewBytes, getPreviewLimitBytes } from '../../utils/filePreviewSafety';
import { getFilePreviewKind } from '../../utils/filePreviewKind';
import { artifactUrl } from '../../utils/artifactAccess';
import { MarkdownHtml } from '../common/MarkdownHtml';
import { ArchiveBrowser } from './ArchiveBrowser';
import { buildRawUrl, withPdfViewerParams } from './filePreviewUrls';
import { CsvTable, FrameViewer, ImageViewer, JsonText, TextFileViewer, XlsxViewer } from './FilePreviewViewers';
import { MediaPlayer } from './MediaPlayer';
import { DockGroup, FileActionButton, ViewerContext, ViewerDock, ViewerMessage } from './viewer';
import './FilePreviewPane.css';

/** Read-only view of any file. The surface around it provides the dock (see ViewerContext). */
export function FilePreviewBody({ item }: { item: ResourceItem }) {
  const kind = getFilePreviewKind(item);
  const rawUrl = buildRawUrl(item);
  const limitBytes = getPreviewLimitBytes(kind);
  const maxBytes = limitBytes ?? Number.MAX_SAFE_INTEGER;
  if (limitBytes !== null && exceedsPreviewLimit(item.size, limitBytes)) {
    return <ViewerMessage text={t('文件大小 {size}，超过 {limit}，不支持在线预览', { size: formatPreviewBytes(item.size || 0), limit: formatPreviewBytes(limitBytes) })} />;
  }
  switch (kind) {
    case 'archive': return <ArchiveBrowser key={item.id} file={item} renderMember={member => <FilePreviewBody item={member} />} />;
    case 'image': return <ImageViewer src={rawUrl} name={item.name} />;
    case 'pdf': return <FrameViewer src={withPdfViewerParams(rawUrl)} />;
    case 'video':
    case 'audio': return <MediaPlayer kind={kind} src={rawUrl} name={item.name} />;
    case 'markdown': return <TextFileViewer key={kind} item={item} maxBytes={maxBytes} render={text => <MarkdownHtml className="jx-preview-md jx-md" markdown={text} />} />;
    case 'json': return <TextFileViewer key={kind} item={item} maxBytes={maxBytes} render={text => <JsonText text={text} />} />;
    case 'csv': return <TextFileViewer key={kind} item={item} maxBytes={maxBytes} render={text => <CsvTable text={text} name={item.name} />} />;
    // HTML is shown as source here: this pane never executes previewed markup.
    case 'html':
    case 'text': return <TextFileViewer key="text" item={item} maxBytes={maxBytes} render={text => <pre className="jx-preview-text">{text}</pre>} />;
    case 'office':
    case 'docx': return <FrameViewer src={withPdfViewerParams(artifactUrl(item, { preview: true }))} />;
    case 'xlsx': return <XlsxViewer item={item} />;
    default: return <ViewerMessage text={t('不能预览这种格式')} />;
  }
}

/** A preview with its own dock, for dialogs and side columns. */
export function FilePreviewPane({ item }: { item: ResourceItem | null }) {
  const [dock, setDock] = useState<HTMLElement | null>(null);
  const [attempt, setAttempt] = useState(0);
  const host = useMemo(() => ({ dock, file: item ?? undefined, reload: () => setAttempt(value => value + 1) }), [dock, item]);
  if (!item) return null;
  return <ViewerContext value={host}>
    <div className="jx-preview">
      {/* Pure opacity: the content may hold an iframe, which transforms would blur. */}
      <div key={`${item.id}:${attempt}`} className="jx-preview-body jx-anim-fadeIn" style={{ animationDuration: '0.18s' }}><FilePreviewBody item={item} /></div>
      <div className="jx-preview-dock"><ViewerDock slotRef={setDock}><DockGroup><FileActionButton icon file={item} /></DockGroup></ViewerDock></div>
    </div>
  </ViewerContext>;
}

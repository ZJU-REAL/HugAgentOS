import { useCallback, useEffect, useState } from 'react';
import { Button, Input, Select, message } from 'antd';
import { Download, ListTree, Pencil, RefreshCw } from 'lucide-react';
import { authFetch, getApiUrl, getKBChunkChildren, getKBChunks, getKBDocumentDetail, updateKBChunk, type KBChunkChild } from '../../api';
import { getFilePreviewKind, type FilePreviewKind } from '../../utils/filePreviewKind';
import { saveBlob } from '../../utils/download';
import { useChunkChildrenExpander } from '../../hooks/useChunkChildrenExpander';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { t } from '../../i18n';
import type { KBChunk, KBDocument, KBItem } from '../../types';
import { MarkdownHtml } from '../common/MarkdownHtml';
import { Blank, FrameTop, IconButton, ListSkeleton } from '../ui';
import { KBChunkImages } from './KBChunkImages';
import { documentSize } from './kbModel';
import { getPreviewLimitBytes, readLimitedBlob } from '../../utils/filePreviewSafety';
import { StandaloneZoomContext } from '../canvas/canvasZoom';
import { DocxRenderer } from '../canvas/renderers/DocxRenderer';
import { PdfRenderer } from '../canvas/renderers/PdfRenderer';
import { TextRenderer } from '../canvas/renderers/TextRenderers';
import { previewErrorMessage } from '../canvas/renderers/previewError';
import { KbTabs } from './KbTabs';


const PREVIEWABLE_KINDS = ['pdf', 'docx', 'image', 'text', 'markdown', 'csv'] as const satisfies readonly FilePreviewKind[];
type KbOriginalKind = typeof PREVIEWABLE_KINDS[number];
const kbOriginalKindOf = (filename: string): KbOriginalKind | null => {
  const k = getFilePreviewKind({ name: filename });
  return (PREVIEWABLE_KINDS as readonly FilePreviewKind[]).includes(k) ? k as KbOriginalKind : null;
};
const kbOriginalUrl = (kbId: string, docId: string) =>
  `${getApiUrl()}/v1/catalog/kb/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(docId)}/original`;
async function downloadKbOriginal(kbId: string, docId: string, filename: string) {
  const res = await authFetch(kbOriginalUrl(kbId, docId));
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  saveBlob(await res.blob(), filename || docId);
}

function ChunkEditor({ kbId, chunk, onSaved, onCancel }: { kbId: string; chunk: KBChunk; onSaved: (chunk: KBChunk) => void; onCancel: () => void }) {
  const [content, setContent] = useState(chunk.content);
  const [tags, setTags] = useState(chunk.tags);
  const [questions, setQuestions] = useState(chunk.questions);
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await updateKBChunk(kbId, chunk.chunk_id, { ...(content !== chunk.content ? { content } : {}), tags, questions });
      onSaved({ ...chunk, content, tags, questions });
    } catch (error) { void message.error(error instanceof Error ? error.message : t('保存失败')); } finally { setBusy(false); }
  }
  return <div className="jx-kbChunkEdit">
    <Input.TextArea autoFocus value={content} aria-label={t('内容')} autoSize={{ minRows: 2, maxRows: 24 }} onChange={event => setContent(event.target.value)} />
    <label><span>{t('关键词')}</span><Select mode="tags" open={false} suffixIcon={null} value={tags} onChange={setTags} placeholder={t('输入后按回车添加')} /></label>
    <label><span>{t('关联问题')}</span><Select mode="tags" open={false} suffixIcon={null} value={questions} onChange={setQuestions} placeholder={t('输入后按回车添加')} /></label>
    <footer><Button type="text" size="small" onClick={onCancel}>{t('取消')}</Button>
      <Button type="primary" size="small" disabled={!content.trim()} loading={busy} onClick={() => void save()}>{t('保存')}</Button></footer>
  </div>;
}

interface KbDocumentViewProps { item: KBItem; doc: KBDocument; offset: number; onBack: () => void; onReindex: () => void }

/** 一份文档：读进去的内容（按块）和原文。 */
export function KbDocumentView({ item, doc, offset, onBack, onReindex }: KbDocumentViewProps) {
  const [view, setView] = useState<'content' | 'original'>('content');
  const [chunks, setChunks] = useState<KBChunk[] | null>(null);
  const [text, setText] = useState(doc.content ?? '');
  const [error, setError] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const fetchChildren = useCallback((parent: string) => getKBChunkChildren(item.id, parent), [item.id]);
  const children = useChunkChildrenExpander<KBChunkChild>(fetchChildren);
  const name = doc.filename || doc.title;
  const kind = doc.original_available ? kbOriginalKindOf(name) : null;

  const load = useCallback(async (isCurrent: () => boolean) => {
    await Promise.allSettled([getKBChunks(item.id, doc.id), getKBDocumentDetail(item.id, doc.id)]).then(([parts, detail]) => {
      if (!isCurrent()) return;
      if (detail.status === 'fulfilled') setText(detail.value.content ?? '');
      if (parts.status === 'fulfilled') setChunks(parts.value);
      else if (detail.status === 'fulfilled') setChunks([]);
      else setError(true);
    });
  }, [item.id, doc.id]);
  useResetOnChange([item.id, doc.id], () => setError(false));
  useEffect(() => {
    let active = true;
    void load(() => active);
    return () => { active = false; };
  }, [load]);

  const download = () => void downloadKbOriginal(item.id, doc.id, name).catch(() => message.error(t('原文下载失败')));
  const size = [documentSize(doc), chunks?.length ? t('{n} 块', { n: chunks.length }) : ''].filter(Boolean).join(t('，'));
  const body = error ? <Blank inline error title={t('内容加载失败')} onRetry={() => { setError(false); void load(() => true); }} />
    : view === 'original' && kind ? <KbOriginalPreview kbId={item.id} docId={doc.id} name={name} kind={kind} />
    : !chunks ? <ListSkeleton />
    : view === 'original' ? (text ? <MarkdownHtml className="jx-md" markdown={text} />
      : <Blank inline title={t('该格式暂不支持预览')} action={doc.original_available && <Button size="small" onClick={download}>{t('下载')}</Button>} />)
    : chunks.length ? <ol className="jx-kbChunks">{chunks.map(chunk => <li key={chunk.chunk_id}>
      <span>{chunk.chunk_index + 1}</span>
      {editing === chunk.chunk_id ? <ChunkEditor kbId={item.id} chunk={chunk} onCancel={() => setEditing(null)} onSaved={saved => {
        setChunks(value => value && value.map(other => other.chunk_id === saved.chunk_id ? saved : other));
        setEditing(null);
      }} /> : <>
        <div><p>{chunk.content}</p><KBChunkImages content={chunk.content} />
          {children.expandedParents.has(chunk.chunk_id) && ((children.childrenMap[chunk.chunk_id]?.length ?? 0) > 0
            ? <ul>{children.childrenMap[chunk.chunk_id].map(child => <li key={child.chunk_id}>{child.content}</li>)}</ul>
            : <ul><li>{t('该分块没有子块')}</li></ul>)}
        </div>
        <aside><span>{chunk.tags.join(t('，'))}</span>{chunk.questions.map(question => <span key={question}>{question}</span>)}
          {/* layout-ok: two icon buttons */}
          <div>
            {item.source === 'local' && <IconButton label={t('查看子块')} icon={<ListTree />} loading={children.loadingParents.has(chunk.chunk_id)} onClick={() => void children.toggle(chunk.chunk_id)} />}
            {item.editable && <IconButton label={t('编辑')} icon={<Pencil />} onClick={() => setEditing(chunk.chunk_id)} />}
          </div>
        </aside>
      </>}
    </li>)}</ol>
    : text ? <MarkdownHtml className="jx-md" markdown={text} />
    : <Blank inline title={t('未识别到文字')} action={item.editable && <Button size="small" onClick={onReindex}>{t('更换解析方式')}</Button>} />;

  return <>
    <FrameTop offset={offset} onBack={onBack}>
      <KbTabs value={view} onChange={setView} items={[{ key: 'content', label: t('内容') }, { key: 'original', label: t('原文') }]} />
      <span className="jx-kbTopNote">{size}</span>
      {item.editable && <IconButton label={t('重新解析')} icon={<RefreshCw />} onClick={onReindex} />}
      {doc.original_available && <IconButton label={t('下载')} icon={<Download />} onClick={download} />}
    </FrameTop>
    <article className={`jx-kbDocument${view === 'original' && kind ? ' is-original' : ''}`}>
      {!(view === 'original' && kind) && <h1>{doc.title.replace(/\.[a-z0-9]{2,5}$/i, '') || doc.id}</h1>}
      {body}
    </article>
  </>;
}

function AuthImage({ url, maxBytes }: { url: string; maxBytes: number }) {
  const [loaded, setLoaded] = useState<{ url: string; src?: string; error?: string } | null>(null);
  const current = loaded?.url === url ? loaded : null;

  useEffect(() => {
    let objectUrl: string | null = null;
    const controller = new AbortController();
    (async () => {
      const resp = await authFetch(url, { signal: controller.signal });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      objectUrl = URL.createObjectURL(await readLimitedBlob(resp, maxBytes));
      if (controller.signal.aborted) URL.revokeObjectURL(objectUrl);
      else setLoaded({ url, src: objectUrl });
    })().catch((err: unknown) => {
      if (!controller.signal.aborted) setLoaded({ url, error: previewErrorMessage(err, t('原文预览失败')) });
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [maxBytes, url]);

  if (current?.error) return <div className="jx-canvas-error">{current.error}</div>;
  if (!current?.src) return <div className="jx-canvas-loading" aria-busy="true"><div className="jx-canvas-spinner" /><span>{t('正在加载原文…')}</span></div>;
  return <img className="jx-kbOriginalImage" src={current.src} alt="" />;
}

/**
 * 外接知识库（WeKnora）文档的原文预览：复用画布的渲染器，按原版式展示 PDF / Word / 文本。
 * 放在 StandaloneZoomContext 里，渲染器固定适应宽度，不会去读写画布页签的缩放。
 */
function KbOriginalPreview({
  kbId, docId, name, kind,
}: { kbId: string; docId: string; name: string; kind: KbOriginalKind }) {
  const url = kbOriginalUrl(kbId, docId);
  const maxBytes = getPreviewLimitBytes(kind) ?? 0;
  return (
    <StandaloneZoomContext.Provider value>
      {kind === 'pdf' && <PdfRenderer url={url} maxBytes={maxBytes} />}
      {kind === 'docx' && <DocxRenderer url={url} maxBytes={maxBytes} />}
      {kind === 'image' && <AuthImage url={url} maxBytes={maxBytes} />}
      {(kind === 'text' || kind === 'markdown' || kind === 'csv') && <TextRenderer url={url} name={name} maxBytes={maxBytes} />}
    </StandaloneZoomContext.Provider>
  );
}

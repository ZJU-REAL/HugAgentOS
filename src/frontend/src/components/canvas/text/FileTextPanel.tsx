import { useEffect, useImperativeHandle, useMemo, useRef, useState, type ReactNode, type Ref } from 'react';
import type { Editor } from '@tiptap/core';
import { Button } from 'antd';
import { Monitor, Smartphone } from 'lucide-react';
import { apiRequest, unwrapData } from '../../../api';
import { ApiResponseError } from '../../../utils/apiError';
import { t } from '../../../i18n';
import { loadJsonPref, saveJsonPref } from '../../../storage';
import type { CanvasArtifact } from '../../../stores/canvasStore';
import { artifactOrigin, artifactUrl } from '../../../utils/artifactAccess';
import { getFilePreviewKind } from '../../../utils/filePreviewKind';
import { DockButton, DockGroup, DockSlot, useViewerHost } from '../../file/viewer';
import { CsvTable } from '../../file/FilePreviewViewers';
import { AskCard, IconButton } from '../../ui';
import { htmlPreviewDocument } from '../htmlPreviewDocument';
import { WRAP_PREF_KEY } from '../renderers/TextRenderers';
import { useCanvasPane, useCanvasPaneId } from '../useCanvasPane';
import { CodeEditor } from './CodeEditor';
import { recordVersion, type FileVersion } from './fileVersions';
import { MarkdownFileEditor } from './MarkdownFileEditor';
import { MarkdownFormatControls } from './MarkdownFormatControls';
import { TextChanges } from './TextChanges';
import { compareUnits, splitUnits } from './compareText';
import './FileTextPanel.css';

export interface FileTextState { canEdit: boolean; dirty: boolean; saving: boolean }
export interface FileTextHandle { save: () => Promise<boolean> }

interface TextDocument {
  file_id: string;
  name: string;
  content: string;
  revision: string;
  size: number;
  can_edit: boolean;
}

/** Text-like files: edit in place when allowed, otherwise the read-only `preview`. */
export function FileTextPanel({ artifact, preview, ref, onStateChange }: {
  artifact: CanvasArtifact;
  ref?: Ref<FileTextHandle>;
  onStateChange?: (state: FileTextState) => void;
  preview: (revision?: string) => ReactNode;
}) {
  const paneId = useCanvasPaneId();
  const activePane = useCanvasPane(s => s.activePane);
  const tabId = useCanvasPane(s => s.activeTabId);
  const updateArtifact = useCanvasPane(s => s.updateArtifact);
  const setTabDirty = useCanvasPane(s => s.setTabDirty);
  const [document, setDocument] = useState<TextDocument>();
  const [draft, setDraft] = useState('');
  const [versions, setVersions] = useState<FileVersion[]>([]);
  const [markdownEditor, setMarkdownEditor] = useState<Editor | null>(null);
  const { compact } = useViewerHost();
  const [comparing, setComparing] = useState(false);
  /** HTML and CSV open as what they describe; the source is one click away. */
  const [view, setView] = useState<'preview' | 'source'>('preview');
  const [phoneWidth, setPhoneWidth] = useState(false);
  const [wrap, setWrap] = useState(() => loadJsonPref(WRAP_PREF_KEY, { wrap: false }).wrap);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  /** Why the text cannot be edited here (too large, not UTF-8, no access); the preview still opens. */
  const [viewOnly, setViewOnly] = useState('');
  const mounted = useRef(false);
  const savingRef = useRef(false);
  const editorRef = useRef<HTMLTextAreaElement>(null);

  const kind = getFilePreviewKind(artifact);
  const isHtml = kind === 'html';
  const isCsv = kind === 'csv';
  const isMarkdown = kind === 'markdown';
  const sourceUrl = artifactUrl(artifact);
  const htmlDraft = useMemo(() => isHtml && document
    ? htmlPreviewDocument(draft, new URL(sourceUrl, window.location.href).href)
    : '', [isHtml, document, draft, sourceUrl]);
  const editing = document?.can_edit === true && artifact.space?.writable !== false;
  const plainText = editing && !isMarkdown && !isHtml && !(isCsv && view === 'preview');
  const readOnly = !!viewOnly || (!!document && !editing);
  const dirty = editing && document !== undefined && draft !== document.content;
  // Unsaved edits already show as the tab's dot; changes count what differs from when it was opened.
  const changeCount = useMemo(() => versions.length && versions[0].content !== draft
    ? compareUnits(splitUnits(versions[0].content, isMarkdown), splitUnits(draft, isMarkdown), isMarkdown).filter(segment => segment.kind === 'change').length
    : 0, [versions, draft, isMarkdown]);
  useEffect(() => {
    onStateChange?.({ canEdit: editing, dirty, saving });
  }, [onStateChange, editing, dirty, saving]);

  const path = artifact.space
    ? '/v1/myspace/text?' + new URLSearchParams({ space: artifact.space.id, path: artifact.space.path })
    : '/v1/file/' + encodeURIComponent(artifact.file_id) + '/text';
  const target = artifactOrigin(artifact);

  const load = async (signal?: AbortSignal): Promise<TextDocument> => {
    const doc = unwrapData<TextDocument>(await apiRequest<unknown>(path, { signal, cache: 'no-store' }, target));
    if (!doc || typeof doc.content !== 'string' || typeof doc.revision !== 'string'
      || typeof doc.can_edit !== 'boolean') throw new Error(t('文本加载失败'));
    return doc;
  };

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    load(controller.signal).then(doc => {
      if (controller.signal.aborted) return;
      setDocument(doc);
      setDraft(doc.content);
      if (tabId) setVersions(recordVersion(tabId, doc.content));
      setError('');
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) setViewOnly(cause instanceof Error ? cause.message : t('文本加载失败'));
    });
    return () => {
      mounted.current = false;
      controller.abort();
    };
  }, [path, target]); // eslint-disable-line react-hooks/exhaustive-deps -- `load` only reads the two keys above

  useEffect(() => {
    if (tabId) setTabDirty(tabId, dirty || saving);
  }, [tabId, setTabDirty, dirty, saving]);

  useEffect(() => {
    if (!dirty && !saving) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty, saving]);

  useEffect(() => { if (editing && ((!isHtml && !isCsv) || view === 'source')) editorRef.current?.focus(); }, [editing, isHtml, isCsv, view]);

  const save = async (base = document): Promise<boolean> => {
    if (!base || savingRef.current) return false;
    if (!dirty) return true;
    if (new TextEncoder().encode(draft).length > 2 * 1024 * 1024) {
      setError(t('保存失败：在线编辑的文件不能超过 2 MB'));
      return false;
    }
    savingRef.current = true;
    setSaving(true);
    setError('');
    setConflict(false);
    try {
      const saved = unwrapData<TextDocument>(await apiRequest<unknown>(path, {
        method: 'PUT',
        body: JSON.stringify({
          content: base.content.includes('\r\n') ? draft.replace(/\r?\n/g, '\r\n') : draft,
          revision: base.revision,
        }),
      }, target));
      if (!mounted.current) return true;
      setDocument(saved);
      setDraft(saved.content);
      if (tabId) setVersions(recordVersion(tabId, saved.content, true));
      updateArtifact({ size: saved.size });
      return true;
    } catch (cause: unknown) {
      if (!mounted.current) return false;
      if (cause instanceof ApiResponseError && cause.status === 409) setConflict(true);
      else setError(cause instanceof Error ? cause.message : t('保存失败'));
      return false;
    } finally {
      savingRef.current = false;
      if (mounted.current) setSaving(false);
    }
  };

  /** Someone saved first: take their version as the base, then compare with it or save over it. */
  const resolveConflict = async (action: 'compare' | 'overwrite') => {
    try {
      const latest = await load();
      if (!mounted.current) return;
      setDocument(latest);
      setConflict(false);
      if (tabId) setVersions([...recordVersion(tabId, latest.content)].reverse());
      if (action === 'compare') setComparing(true); else await save(latest);
    } catch (cause: unknown) {
      if (mounted.current) setError(cause instanceof Error ? cause.message : t('文本加载失败'));
    }
  };

  // Capture while editing, before the panel's generic Ctrl+S browser guard.
  useEffect(() => {
    if (!editing || activePane !== paneId) return;
    const keydown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        event.stopImmediatePropagation();
        void save();
      }
    };
    window.addEventListener('keydown', keydown, true);
    return () => window.removeEventListener('keydown', keydown, true);
  });

  useImperativeHandle(ref, () => ({ save: () => save() }));

  const editor = <CodeEditor ref={editorRef} tabId={tabId} value={draft} wrap={wrap} readOnly={!editing} disabled={saving} onChange={setDraft} />;
  const frame = <iframe title={t('HTML预览')} srcDoc={htmlDraft} sandbox="allow-scripts" className="jx-canvas-html-frame" />;
  const toggleWrap = () => setWrap(value => { saveJsonPref(WRAP_PREF_KEY, { wrap: !value }); return !value; });

  let content: ReactNode;
  if (comparing) content = <TextChanges text={draft} versions={versions} prose={isMarkdown} onChange={editing ? setDraft : undefined} onClose={() => setComparing(false)} />;
  else if (isHtml && document) content = <div className={`jx-canvas-html${view === 'source' ? ' is-source' : phoneWidth ? ' is-phone' : ''}`}>{view === 'source' && editor}{frame}</div>;
  else if (isCsv && document && view === 'preview') content = <CsvTable text={draft} name={artifact.name} />;
  else if (editing) content = isMarkdown ? <MarkdownFileEditor value={draft} disabled={saving} onChange={setDraft} onEditor={setMarkdownEditor} /> : editor;
  else content = preview(document?.revision);

  return <>
    {content}
    {!comparing && <DockSlot>
      {markdownEditor && !compact && <MarkdownFormatControls editor={markdownEditor} />}
      {(isHtml || isCsv) && document && <DockGroup label={t('查看方式')}>
        <DockButton active={view === 'preview'} onClick={() => setView('preview')}>{isCsv ? t('表格') : t('预览')}</DockButton>
        <DockButton active={view === 'source'} onClick={() => setView('source')}>{t('源码')}</DockButton>
      </DockGroup>}
      {isHtml && document && view === 'preview' && !compact && <DockGroup label={t('预览宽度')}>
        <IconButton label={t('电脑宽度')} icon={<Monitor />} active={!phoneWidth} onClick={() => setPhoneWidth(false)} />
        <IconButton label={t('手机宽度')} icon={<Smartphone />} active={phoneWidth} onClick={() => setPhoneWidth(true)} />
      </DockGroup>}
      {(changeCount > 0 || readOnly || plainText) && <DockGroup>
        {readOnly && <span className="jx-dock-note" title={viewOnly || undefined}>{t('只读')}</span>}
        {changeCount > 0 && <DockButton onClick={() => setComparing(true)}>{t('改动 {n}', { n: changeCount })}</DockButton>}
        {plainText && <DockButton active={wrap} onClick={toggleWrap}>{t('换行')}</DockButton>}
      </DockGroup>}
    </DockSlot>}
    {error && <div className="jx-canvasNotice" role="alert">
      <span>{error}</span><Button size="small" onClick={() => { void save(); }}>{t('重新保存')}</Button>
    </div>}
    {conflict && <AskCard className="jx-canvasAskCard" title={t('文件已被修改，当前修改尚未保存')} actions={<>
      <Button type="primary" onClick={() => { void resolveConflict('compare'); }}>{t('查看改动')}</Button>
      <Button onClick={() => { void resolveConflict('overwrite'); }}>{t('覆盖保存')}</Button>
      <Button type="text" onClick={() => setConflict(false)}>{t('稍后处理')}</Button>
    </>} />}
  </>;
}

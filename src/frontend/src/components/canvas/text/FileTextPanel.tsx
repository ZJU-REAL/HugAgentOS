import { useEffect, useImperativeHandle, useMemo, useReducer, useRef, useState, type ReactNode, type Ref } from 'react';
import { Editor } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import { TableKit } from '@tiptap/extension-table';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import { Button, Dropdown, Input, Popover } from 'antd';
import { Bold, ChevronDown, Link, ListChecks, Monitor, Smartphone, Table2 } from 'lucide-react';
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
import { useCanvasPane, useCanvasPaneId } from '../useCanvasPane';
import { useRegisterCanvasDocument, type CanvasDocument } from '../canvasDocument';
import { findOffsets, lineAt } from '../find/textSearch';
import { recordVersion, type FileVersion } from './fileVersions';
import { editorMarkdownParser, MarkdownLiterals } from '../../chat/composerMarkdown';
import { TextChanges } from './TextChanges';
import { compareUnits, splitUnits } from './compareText';
import './FileTextPanel.css';
import { WRAP_PREF_KEY } from '../../../constants/storage';

export interface FileTextState { canEdit: boolean; dirty: boolean; saving: boolean }
export interface FileTextHandle { save: () => Promise<boolean> }
interface TextDocument { file_id: string; name: string; content: string; revision: string; size: number; can_edit: boolean }

export function FileTextPanel({ artifact, preview, ref, onStateChange }: {
  artifact: CanvasArtifact; ref?: Ref<FileTextHandle>; onStateChange?: (state: FileTextState) => void; preview: (revision?: string) => ReactNode;
}) {
  const paneId = useCanvasPaneId();
  const activePane = useCanvasPane((s) => s.activePane);
  const tabId = useCanvasPane((s) => s.activeTabId);
  const updateArtifact = useCanvasPane((s) => s.updateArtifact);
  const setTabDirty = useCanvasPane((s) => s.setTabDirty);
  const [document, setDocument] = useState<TextDocument>();
  const [draft, setDraft] = useState('');
  const [versions, setVersions] = useState<FileVersion[]>([]);
  const [markdownEditor, setMarkdownEditor] = useState<Editor | null>(null);
  const { compact } = useViewerHost();
  const [comparing, setComparing] = useState(false);
  const [view, setView] = useState<'preview' | 'source'>('preview');
  const [phoneWidth, setPhoneWidth] = useState(false);
  const [wrap, setWrap] = useState(() => loadJsonPref(WRAP_PREF_KEY, { wrap: false }).wrap);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [viewOnly, setViewOnly] = useState('');
  const mounted = useRef(false);
  const savingRef = useRef(false);
  const editorRef = useRef<HTMLTextAreaElement>(null);

  const kind = getFilePreviewKind(artifact);
  const isHtml = kind === 'html', isCsv = kind === 'csv', isMarkdown = kind === 'markdown';
  const sourceUrl = artifactUrl(artifact);
  const htmlDraft = useMemo(() => (isHtml && document ? htmlPreviewDocument(draft, new URL(sourceUrl, window.location.href).href) : ''), [isHtml, document, draft, sourceUrl]);
  const editing = document?.can_edit === true && artifact.space?.writable !== false;
  const plainText = editing && !isMarkdown && !isHtml && !(isCsv && view === 'preview');
  const readOnly = !!viewOnly || (!!document && !editing);
  const dirty = editing && document !== undefined && draft !== document.content;
  const changeCount = useMemo(() => (versions.length && versions[0].content !== draft
    ? compareUnits(splitUnits(versions[0].content, isMarkdown), splitUnits(draft, isMarkdown), isMarkdown).filter((s) => s.kind === 'change').length
    : 0), [versions, draft, isMarkdown]);

  useEffect(() => { onStateChange?.({ canEdit: editing, dirty, saving }); }, [onStateChange, editing, dirty, saving]);

  const path = artifact.space
    ? '/v1/myspace/text?' + new URLSearchParams({ space: artifact.space.id, path: artifact.space.path })
    : '/v1/file/' + encodeURIComponent(artifact.file_id) + '/text';
  const target = artifactOrigin(artifact);

  const load = async (signal?: AbortSignal): Promise<TextDocument> => {
    const doc = unwrapData<TextDocument>(await apiRequest<unknown>(path, { signal, cache: 'no-store' }, target));
    if (!doc || typeof doc.content !== 'string' || typeof doc.revision !== 'string' || typeof doc.can_edit !== 'boolean') throw new Error(t('文本加载失败'));
    return doc;
  };

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    load(controller.signal).then((doc) => {
      if (controller.signal.aborted) return;
      setDocument(doc); setDraft(doc.content);
      if (tabId) setVersions(recordVersion(tabId, doc.content));
      setError('');
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) setViewOnly(cause instanceof Error ? cause.message : t('文本加载失败'));
    });
    return () => { mounted.current = false; controller.abort(); };
  }, [path, target]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (tabId) setTabDirty(tabId, dirty || saving); }, [tabId, setTabDirty, dirty, saving]);
  useEffect(() => {
    if (!dirty && !saving) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty, saving]);
  useEffect(() => { if (editing && ((!isHtml && !isCsv) || view === 'source')) editorRef.current?.focus(); }, [editing, isHtml, isCsv, view]);

  const save = async (base = document): Promise<boolean> => {
    if (!base || savingRef.current) return false;
    if (!dirty) return true;
    if (new TextEncoder().encode(draft).length > 2 * 1024 * 1024) { setError(t('保存失败：在线编辑的文件不能超过 2 MB')); return false; }
    savingRef.current = true; setSaving(true); setError(''); setConflict(false);
    try {
      const saved = unwrapData<TextDocument>(await apiRequest<unknown>(path, {
        method: 'PUT',
        body: JSON.stringify({ content: base.content.includes('\r\n') ? draft.replace(/\r?\n/g, '\r\n') : draft, revision: base.revision }),
      }, target));
      if (!mounted.current) return true;
      setDocument(saved); setDraft(saved.content);
      if (tabId) setVersions(recordVersion(tabId, saved.content, true));
      updateArtifact({ size: saved.size });
      return true;
    } catch (cause: unknown) {
      if (!mounted.current) return false;
      if (cause instanceof ApiResponseError && cause.status === 409) setConflict(true);
      else setError(cause instanceof Error ? cause.message : t('保存失败'));
      return false;
    } finally { savingRef.current = false; if (mounted.current) setSaving(false); }
  };

  const resolveConflict = async (action: 'compare' | 'overwrite') => {
    try {
      const latest = await load();
      if (!mounted.current) return;
      setDocument(latest); setConflict(false);
      if (tabId) setVersions([...recordVersion(tabId, latest.content)].reverse());
      if (action === 'compare') setComparing(true); else await save(latest);
    } catch (cause: unknown) { if (mounted.current) setError(cause instanceof Error ? cause.message : t('文本加载失败')); }
  };

  useEffect(() => {
    if (!editing || activePane !== paneId) return;
    const keydown = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); e.stopImmediatePropagation(); void save(); } };
    window.addEventListener('keydown', keydown, true);
    return () => window.removeEventListener('keydown', keydown, true);
  });
  useImperativeHandle(ref, () => ({ save: () => save() }));

  const editor = <CodeEditor ref={editorRef} tabId={tabId} value={draft} wrap={wrap} readOnly={!editing} disabled={saving} onChange={setDraft} />;
  const frame = <iframe title={t('HTML预览')} srcDoc={htmlDraft} sandbox="allow-scripts" className="jx-canvas-html-frame" />;
  const toggleWrap = () => setWrap((v) => { saveJsonPref(WRAP_PREF_KEY, { wrap: !v }); return !v; });

  const content = comparing ? <TextChanges text={draft} versions={versions} prose={isMarkdown} onChange={editing ? setDraft : undefined} onClose={() => setComparing(false)} />
    : isHtml && document ? <div className={`jx-canvas-html${view === 'source' ? ' is-source' : phoneWidth ? ' is-phone' : ''}`}>{view === 'source' && editor}{frame}</div>
    : isCsv && document && view === 'preview' ? <CsvTable text={draft} name={artifact.name} />
    : editing ? (isMarkdown ? <MarkdownFileEditor value={draft} disabled={saving} onChange={setDraft} onEditor={setMarkdownEditor} /> : editor)
    : preview(document?.revision);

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
    {error && <div className="jx-canvasNotice" role="alert"><span>{error}</span><Button size="small" onClick={() => void save()}>{t('重新保存')}</Button></div>}
    {conflict && <AskCard className="jx-canvasAskCard" title={t('文件已被修改，当前修改尚未保存')} actions={<>
      <Button type="primary" onClick={() => void resolveConflict('compare')}>{t('查看改动')}</Button>
      <Button onClick={() => void resolveConflict('overwrite')}>{t('覆盖保存')}</Button>
      <Button type="text" onClick={() => setConflict(false)}>{t('稍后处理')}</Button>
    </>} />}
  </>;
}

function MarkdownFormatControls({ editor }: { editor: Editor }) {
  const [, refresh] = useReducer((n: number) => n + 1, 0);
  useEffect(() => { editor.on('transaction', refresh); return () => { editor.off('transaction', refresh); }; }, [editor]);
  const level = ([1, 2, 3] as const).find((v) => editor.isActive('heading', { level: v }));
  const run = () => editor.chain().focus();
  return <DockGroup label={t('格式')}>
    <Dropdown trigger={['click']} placement="top" menu={{ items: [
      { key: 'text', label: t('正文'), onClick: () => { run().setParagraph().run(); } },
      ...([1, 2, 3] as const).map((v) => ({ key: String(v), label: t('标题 {n}', { n: v }), onClick: () => { run().setHeading({ level: v }).run(); } })),
    ] }}><DockButton>{level ? t('标题 {n}', { n: level }) : t('正文')}<ChevronDown /></DockButton></Dropdown>
    <IconButton label={t('加粗')} icon={<Bold />} active={editor.isActive('bold')} onClick={() => { run().toggleBold().run(); }} />
    <IconButton label={t('待办')} icon={<ListChecks />} active={editor.isActive('taskList')} onClick={() => { run().toggleTaskList().run(); }} />
    <IconButton label={t('插入表格')} icon={<Table2 />} onClick={() => { run().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run(); }} />
    <LinkControl editor={editor} />
  </DockGroup>;
}

function LinkControl({ editor }: { editor: Editor }) {
  const [open, setOpen] = useState(false);
  const active = editor.isActive('link');
  const apply = (href: string) => {
    const chain = editor.chain().focus().extendMarkRange('link');
    if (href.trim()) chain.setLink({ href: href.trim() }).run(); else chain.unsetLink().run();
    setOpen(false);
  };
  return <Popover trigger="click" open={open} onOpenChange={setOpen} destroyOnHidden content={
    <Input autoFocus style={{ width: 260 }} placeholder="https://" aria-label={t('链接地址')}
      defaultValue={String(editor.getAttributes('link').href ?? '')} onPressEnter={(e) => apply(e.currentTarget.value)} />}>
    <IconButton label={t('链接')} icon={<Link />} active={active} disabled={!active && editor.state.selection.empty} />
  </Popover>;
}

function CodeEditor({ value, readOnly, disabled, wrap = false, tabId, ref, onChange }: {
  value: string; readOnly?: boolean; disabled?: boolean; wrap?: boolean; tabId: string | null; ref?: Ref<HTMLTextAreaElement>; onChange: (value: string) => void;
}) {
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const gutterRef = useRef<HTMLDivElement>(null);
  const listeners = useRef(new Set<() => void>());
  const lineCount = useMemo(() => value.split('\n').length, [value]);
  useEffect(() => { listeners.current.forEach((l) => l()); }, [value]);

  const doc = useMemo<CanvasDocument>(() => ({ find: {
    search: async (query) => {
      const text = areaRef.current?.value ?? '';
      return findOffsets(text, query).map((offset) => ({
        text: lineAt(text, offset),
        page: text.slice(0, offset).split('\n').length,
        range: () => null,
        reveal: async () => {
          const area = areaRef.current;
          if (!area) return;
          area.setSelectionRange(offset, offset + query.length);
          area.scrollTop = (text.slice(0, offset).split('\n').length - 1) * parseFloat(getComputedStyle(area).lineHeight) - area.clientHeight / 2;
        },
      }));
    },
    subscribe: (listener) => { listeners.current.add(listener); return () => { listeners.current.delete(listener); }; },
  } }), []);
  useRegisterCanvasDocument(tabId, doc);

  return <div className="jx-codeEditor">
    {!wrap && <div ref={gutterRef} className="jx-codeEditor-gutter" aria-hidden>{Array.from({ length: lineCount }, (_, i) => i + 1).join('\n')}</div>}
    <textarea ref={(el) => { areaRef.current = el; if (typeof ref === 'function') ref(el); else if (ref) ref.current = el; }}
      className={wrap ? 'is-wrapped' : ''} aria-label={t('文件内容')} value={value} readOnly={readOnly} disabled={disabled} spellCheck={false}
      onChange={(e) => onChange(e.target.value)} onScroll={(e) => { if (gutterRef.current) gutterRef.current.scrollTop = e.currentTarget.scrollTop; }} />
  </div>;
}

function MarkdownFileEditor({ value, disabled, onChange, onEditor }: {
  value: string; disabled: boolean; onChange: (value: string) => void; onEditor: (editor: Editor | null) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const editorRef = useRef<Editor | null>(null);
  const initialValue = useRef(value);
  const onChangeRef = useRef(onChange);
  useEffect(() => { onChangeRef.current = onChange; }, [onChange]);

  useEffect(() => {
    if (!host.current) return;
    const editor = new Editor({
      element: host.current, content: initialValue.current, contentType: 'markdown',
      extensions: [
        StarterKit.configure({ underline: false, trailingNode: false, link: { openOnClick: false } }),
        TableKit, TaskList, TaskItem.configure({ nested: true }), ...MarkdownLiterals,
        Markdown.configure({ marked: editorMarkdownParser(), markedOptions: { gfm: true, breaks: true } }),
      ],
      editorProps: { attributes: { class: 'jx-fileMarkdownEditor jx-md', role: 'textbox', 'aria-label': t('文件内容'), 'aria-multiline': 'true' } },
      onUpdate: () => onChangeRef.current(editor.getMarkdown()),
    });
    editorRef.current = editor; onEditor(editor);
    return () => { editorRef.current = null; onEditor(null); editor.destroy(); };
  }, [onEditor]);

  useEffect(() => {
    const editor = editorRef.current;
    if (editor && editor.getMarkdown().replace(/\r\n/g, '\n') !== value.replace(/\r\n/g, '\n')) {
      editor.commands.setContent(value, { contentType: 'markdown', emitUpdate: false });
    }
  }, [value]);
  useEffect(() => { editorRef.current?.setEditable(!disabled, false); }, [disabled]);

  return <div ref={host} className="jx-fileMarkdownHost" />;
}

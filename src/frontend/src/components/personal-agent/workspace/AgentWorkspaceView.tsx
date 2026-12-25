import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button, message } from 'antd';
import { ArrowLeft, Folder, FolderOpen, Link2, RotateCw } from 'lucide-react';
import { SkeletonLines } from '../../common/LoadState';
import { AskCard, Blank, FileGlyph, FrameTop, IconButton, Row, Split } from '../../ui';
import { t } from '../../../i18n';
import { userMarkdownHtml } from '../../../utils/userMarkdown';
import { useAgentNameStore } from '../shared/agentName';
import { when } from '../shared/when';
import { errorText, personalApi, type WorkspaceEntry, type WorkspaceFile, type WorkspaceTree } from '../api';
import { LineEditor } from './LineEditor';
import { isConflict } from './memoryText';
import '../personal-agent.css';
import './memory-panel.css';
import { formatPreviewBytes } from '../../../utils/filePreviewSafety';

const ROOT = '/workspace';
const DEFAULT_FILE = ROOT + '/SOUL.md';
const CHANGED = 'File changed since it was opened';

const parentOf = (path: string) => path.slice(0, path.lastIndexOf('/'));

/** The files shown, folders before files: the top level, and whatever lies inside opened folders. */
function visible(entries: WorkspaceEntry[], open: Set<string>) {
  const children = new Map<string, WorkspaceEntry[]>();
  for (const entry of entries) children.set(parentOf(entry.path), [...(children.get(parentOf(entry.path)) || []), entry]);
  const walk = (path: string, depth: number): { entry: WorkspaceEntry; depth: number }[] => (children.get(path) || [])
    .sort((a, b) => Number(b.type === 'dir') - Number(a.type === 'dir'))
    .flatMap(entry => [{ entry, depth }, ...(entry.type === 'dir' && open.has(entry.path) ? walk(entry.path, depth + 1) : [])]);
  return walk(ROOT, 0);
}

/** My Space view of the Personal Agent's permanent workspace files. */
export function AgentWorkspaceView() {
  const name = useAgentNameStore(s => s.name);
  const [tree, setTree] = useState<WorkspaceTree>();
  const [treeError, setTreeError] = useState('');
  const [selected, setSelected] = useState<string | undefined>(DEFAULT_FILE);
  const [file, setFile] = useState<WorkspaceFile>();
  const [fileError, setFileError] = useState('');
  const [draft, setDraft] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [leaving, setLeaving] = useState<{ path?: string }>();
  // Folders start closed, showing only their names; the user opens the ones they want.
  const [open, setOpen] = useState<Set<string>>(new Set());
  // How many entries to list; "展示更多" doubles what the server returned. Unset: the server default.
  const [limit, setLimit] = useState<number>();
  const [loadingMore, setLoadingMore] = useState(false);

  const loadTree = useCallback(async () => {
    setTreeError('');
    try { setTree(await personalApi.workspaceTree(limit)); } catch (exc) { setTreeError(errorText(exc)); }
  }, [limit]);
  const showMore = () => { setLoadingMore(true); setLimit((tree?.entries?.length || 0) * 2); };
  useEffect(() => setLoadingMore(false), [tree, treeError]);
  const loadFile = useCallback(async (path: string) => {
    setFile(undefined); setFileError(''); setDraft(undefined); setConflict(false);
    try { setFile(await personalApi.workspaceFile(path)); } catch (exc) { setFileError(errorText(exc)); }
  }, []);
  useEffect(() => { void loadTree(); }, [loadTree]);
  useEffect(() => { if (tree?.exists && selected) void loadFile(selected); }, [tree?.exists, selected, loadFile]);
  const rows = useMemo(() => visible(tree?.entries || [], open), [tree, open]);

  const dirty = draft !== undefined && draft !== (file?.content ?? '');
  const go = (path?: string) => { if (path === selected) return; if (dirty) setLeaving({ path }); else setSelected(path); };
  const toggle = (path: string) => setOpen(current => { const next = new Set(current); if (!next.delete(path)) next.add(path); return next; });

  async function save(etag = file?.etag) {
    if (!file || draft === undefined) return false;
    setSaving(true); setConflict(false);
    try {
      setFile(await personalApi.saveWorkspaceFile(file.path, draft, etag));
      setDraft(undefined);
      message.success(t('已保存，下个任务生效'));
      void loadTree();
      // The name line of IDENTITY.md renames the agent; refresh the navigation labels.
      if (file.path === ROOT + '/IDENTITY.md') void useAgentNameStore.getState().reload();
      return true;
    } catch (exc) {
      if (isConflict(exc) || errorText(exc) === CHANGED) setConflict(true); else message.error(errorText(exc));
      return false;
    } finally { setSaving(false); }
  }
  async function overwrite() {
    if (!file) return;
    try { await save((await personalApi.workspaceFile(file.path)).etag); } catch (exc) { message.error(errorText(exc)); }
  }

  const top = <FrameTop mobileHeader><span className="pa-title">{t('{name} 的工作区', { name })} <i>/workspace</i></span>
    <IconButton label={t('刷新')} icon={<RotateCw />} onClick={() => { void loadTree(); if (selected && !dirty) void loadFile(selected); }} /></FrameTop>;
  if (tree && !tree.available) return <>{top}<Blank title={t('工作区未配置，请联系管理员')} /></>;
  if (tree && !tree.exists) return <>{top}<Blank title={t('工作区尚未创建')} detail={t('首次对话后自动创建', { name })} /></>;
  const fileName = file?.path.split('/').pop() || '';
  return <>{top}<Split width={244} list={<nav className="pa-mem-nav" aria-label={t('工作区文件')}>
    {treeError ? <Blank error title={treeError} action={<Button size="small" onClick={() => void loadTree()}>{t('重新加载')}</Button>} /> : !tree ? <SkeletonLines rows={6} />
      : rows.map(({ entry, depth }) => {
        const folder = entry.type === 'dir';
        return <div key={entry.path} style={{ paddingLeft: depth * 16 }}><Row icon={folder ? (open.has(entry.path) ? <FolderOpen aria-hidden="true" /> : <Folder aria-hidden="true" />) : entry.type === 'link' ? <Link2 aria-hidden="true" /> : <FileGlyph name={entry.name} />} muted={entry.type === 'link' || entry.type === 'other'}
          title={<span title={entry.role ? t(entry.role) : undefined}>{entry.name}</span>} selected={entry.path === selected}
          onClick={folder ? () => toggle(entry.path) : entry.type === 'file' ? () => go(entry.path) : undefined} /></div>;
      })}
    {tree?.truncated && !treeError && <Button type="link" size="small" className="pa-mem-more" loading={loadingMore} onClick={showMore}>{t('展示更多')}</Button>}
  </nav>}>
    {selected && <article className="pa-view" aria-label={fileName}>
      <div className="pa-scroll">{fileError ? <Blank error title={fileError} action={<Button size="small" onClick={() => void loadFile(selected)}>{t('重新加载')}</Button>} />
        : !file ? <div className="pa-doc"><SkeletonLines rows={8} /></div>
        : draft !== undefined ? <LineEditor autoFocus label={fileName} value={draft} onChange={setDraft} />
        : <div className="pa-doc"><IconButton className="pa-back" label={t('返回')} icon={<ArrowLeft />} onClick={() => go(undefined)} />
          {file.binary ? <Blank title={t('该文件不支持预览')} /> : file.path.endsWith('.md') ? <div className="jx-md pa-mem-report" dangerouslySetInnerHTML={{ __html: userMarkdownHtml(file.content ?? '') }} /> : <pre>{file.content}</pre>}
          {file.truncated && <p className="pa-muted">{t('文件较大，仅显示前 1 MB')}</p>}</div>}
      </div>
      {leaving ? <AskCard className="pa-view-ask" title={t('保存“{name}”的修改？', { name: fileName })} actions={<>
        <Button type="primary" loading={saving} onClick={() => void save().then(ok => { if (ok) setSelected(leaving.path); setLeaving(undefined); })}>{t('保存')}</Button>
        <Button disabled={saving} onClick={() => { setSelected(leaving.path); setLeaving(undefined); setDraft(undefined); }}>{t('不保存')}</Button><Button type="text" disabled={saving} onClick={() => setLeaving(undefined)}>{t('继续编辑')}</Button></>} />
        : conflict ? <AskCard className="pa-view-ask" title={t('{name} 刚刚修改了此文件', { name })} actions={<>
          <Button type="primary" onClick={() => void loadFile(selected)}>{t('查看新版本')}</Button><Button loading={saving} onClick={() => void overwrite()}>{t('保留我的修改')}</Button></>} />
        : file && <div className="pa-bar">{draft === undefined ? <><span>{formatPreviewBytes(file.size)}{t('，{time}', { time: when(file.modified, true) })}</span>{file.editable && <Button size="small" onClick={() => setDraft(file.content ?? '')}>{t('编辑')}</Button>}</>
          : <><Button type="text" size="small" disabled={saving} onClick={() => setDraft(undefined)}>{t('取消')}</Button><Button size="small" type="primary" loading={saving} onClick={() => void save()}>{t('保存')}</Button></>}</div>}
    </article>}
  </Split></>;
}

import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Dropdown, Tooltip, message } from 'antd';
import { ArrowLeft, ChevronDown, ChevronUp, History, LoaderCircle, RotateCw } from 'lucide-react';
import { SkeletonLines } from '../../common/LoadState';
import { AskCard, Blank, IconButton } from '../../ui';
import { personalApi, errorText, type MemoryLintFinding, type MemoryPage, type WorkspaceFile } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import { LineEditor } from './LineEditor';
import type { ChangeFilter } from './MemoryChanges';
import { blocks, inline, isConflict, lintFindings, parsePage, type Block, type Inline } from './memoryText';
import { pageTitle, typeLabel } from './memoryLabels';

const SOURCE_KINDS: Record<string, string> = { conv: '对话', chan: '渠道会话', task: '后台任务' };

interface Handlers { pages: MemoryPage[]; agentName: string; onOpen: (path: string) => void; onSource: (id: string) => void }
type Source = Extract<Inline, { kind: 'source' }>;

/** Where a fact came from: grey at the end of its line, with what can be looked up behind it. */
function SourceLink({ source, onSource }: { source: Source; onSource: (id: string) => void }) {
  const kind = source.sourceKind ? t(SOURCE_KINDS[source.sourceKind]) : source.id;
  return <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: [
    { key: 'id', type: 'group', label: t('{id}，截至 {date}', { id: source.id, date: source.asOf }) },
    { key: 'changes', icon: <History />, label: t('该来源的修改'), onClick: () => onSource(source.id) }] }}>
    <button type="button" className="pa-mem-source" aria-label={t('来源 {id}', { id: source.id })}>{kind} {source.asOf.slice(5)}</button>
  </Dropdown>;
}

/** One line of page text: links, superseded values and the agent's own judgements. Sources are shown apart. */
function InlineText({ text, handlers }: { text: string; handlers: Handlers }) {
  return <>{inline(text).map((part, index) => {
    switch (part.kind) {
      case 'source': return null;
      case 'link': {
        const page = handlers.pages.find(item => item.name === part.slug);
        return page ? <Tooltip key={index} title={page.description || undefined}><button type="button" className="pa-mem-link" onClick={() => handlers.onOpen(page.path)}>{pageTitle(page)}</button></Tooltip>
          : <Tooltip key={index} title={t('页面不存在')}><span className="pa-mem-missing" tabIndex={0}>{part.slug}</span></Tooltip>;
      }
      case 'superseded': return <Tooltip key={index} title={t('{date} 之前是这个值', { date: part.until })}><s>{part.value}</s></Tooltip>;
      case 'observation': return <span key={index}>{t('（{name} 的判断）', { name: handlers.agentName })}</span>;
      case 'strong': return <strong key={index}>{part.text}</strong>;
      case 'code': return <code key={index}>{part.text}</code>;
      default: return <span key={index}>{part.text}</span>;
    }
  })}</>;
}

function BlockView({ block, handlers, onEdit }: { block: Block; handlers: Handlers; onEdit?: () => void }): ReactNode {
  if (block.kind === 'heading') return <h2>{block.text}</h2>;
  if (block.kind === 'stub') return <p className="pa-note">{t('已合并到')}<InlineText text={'[[' + block.target + ']]'} handlers={handlers} /></p>;
  const sources = inline(block.text).filter((part): part is Source => part.kind === 'source');
  const from = sources.length > 0 && <span className="pa-mem-sources">{sources.map((source, index) => <SourceLink key={index} source={source} onSource={handlers.onSource} />)}</span>;
  if (block.kind === 'fact' && block.conflict) return <AskCard title={<InlineText text={block.text.slice('CONFLICT:'.length).trim()} handlers={handlers} />}
    actions={<>{onEdit && <Button onClick={onEdit}>{t('修改')}</Button>}{from}</>} />;
  return <div className={'pa-mem-fact' + (block.kind === 'fact' && block.depth ? ' is-nested' : '')}><span><InlineText text={block.text} handlers={handlers} /></span>{from}</div>;
}

interface MemoryPageViewProps {
  path: string;
  page?: MemoryPage;
  pages: MemoryPage[];
  busy?: boolean;
  agentName: string;
  onOpen: (path: string | null) => void;
  onChanges: (filter: ChangeFilter) => void;
  onDirty: (dirty: boolean) => void;
  leaving: boolean;
  onLeave: (go: boolean) => void;
  onSaved: () => void;
}

/** A memory page, read as prose and edited as its source text. */
export function MemoryPageView({ path, page, pages, busy, agentName, onOpen, onChanges, onDirty, leaving, onLeave, onSaved }: MemoryPageViewProps) {
  const [file, setFile] = useState<WorkspaceFile>();
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [problems, setProblems] = useState<MemoryLintFinding[]>([]);
  const [at, setAt] = useState(0);
  const [conflict, setConflict] = useState(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    try { const next = await personalApi.workspaceFile(path, signal); if (!signal?.aborted) { setFile(next); setError(''); } }
    catch (exc) { if (!signal?.aborted) setError(errorText(exc)); }
  }, [path]);
  useEffect(() => { const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [load]);
  useEffect(() => { onDirty(draft !== undefined && draft !== (file?.content ?? '')); }, [draft, file, onDirty]);

  async function save(etag = file?.etag) {
    if (!file || draft === undefined) return false;
    setSaving(true); setProblems([]); setConflict(false);
    try {
      setFile(await personalApi.saveWorkspaceFile(file.path, draft, etag));
      setDraft(undefined); onDirty(false); onSaved();
      message.success(t('已保存，可在修改记录中撤销'));
      return true;
    } catch (exc) {
      const findings = lintFindings(exc);
      setAt(0);
      setProblems(findings.length ? findings : [{ level: 'block', rule: '', path, detail: errorText(exc) }]);
      setConflict(isConflict(exc) && !busy);
      return false;
    } finally { setSaving(false); }
  }
  /** Keep the owner's text: it goes over the version that came in between. */
  async function overwrite() {
    try { const latest = await personalApi.workspaceFile(path); setFile(latest); await save(latest.etag); } catch (exc) { message.error(errorText(exc)); }
  }
  const stop = () => { setDraft(undefined); setProblems([]); setConflict(false); };

  if (error) return <Blank error title={error} action={<Button size="small" onClick={() => void load()}>{t('重新加载')}</Button>} />;
  if (!file) return <div className="pa-doc"><SkeletonLines rows={8} /></div>;
  const { meta, body } = parsePage(file.content ?? '');
  const title = page ? pageTitle(page) : meta.aliases[0] || meta.name || path.split('/').pop()!;
  const names = meta.aliases.filter(alias => alias !== title);
  const edit = file.editable ? () => { setDraft(file.content ?? ''); setProblems([]); } : undefined;
  const handlers: Handlers = { pages, agentName, onOpen, onSource: id => onChanges({ source_id: id }) };
  const about = [names.length ? t('别名：{names}', { names: names.map(alias => '“' + alias + '”').join('、') }) : '', meta.type && typeLabel(meta.type), meta.status === 'archived' ? t('已归档') : ''].filter(Boolean).join(t('，'));

  return <article className="pa-view" aria-label={title}>
    <div className="pa-scroll">
      {draft !== undefined ? <LineEditor autoFocus label={t('页面原文')} value={draft} onChange={setDraft} />
        : <div className="pa-doc">
          <header><IconButton className="pa-back" label={t('返回')} icon={<ArrowLeft />} onClick={() => onOpen(null)} /><h1>{title}</h1>{about && <small>{about}</small>}</header>
          {blocks(body).map((block, index) => <BlockView key={index} block={block} handlers={handlers} onEdit={edit} />)}
        </div>}
    </div>
    {leaving ? <AskCard className="pa-view-ask" title={t('保存“{name}”的修改？', { name: title })} actions={<>
      <Button type="primary" loading={saving} onClick={() => void save().then(ok => { if (ok) onLeave(true); else onLeave(false); })}>{t('保存')}</Button>
      <Button disabled={saving} onClick={() => onLeave(true)}>{t('不保存')}</Button><Button type="text" disabled={saving} onClick={() => onLeave(false)}>{t('继续编辑')}</Button></>} />
      : conflict ? <AskCard className="pa-view-ask" title={t('{name} 刚刚修改了此页面', { name: agentName })} actions={<>
        <Button type="primary" onClick={() => { stop(); void load(); }}>{t('查看新版本')}</Button><Button loading={saving} onClick={() => void overwrite()}>{t('保留我的修改')}</Button></>} />
      : <div className="pa-bar" role="status">{draft === undefined ? <>
        {(meta.updated || file.modified) && <span>{t('{time} 更新', { time: when(file.modified, true) })}</span>}
        <Button type="text" size="small" onClick={() => onChanges({ path: file.path })}>{t('修改记录')}</Button>
        <IconButton label={t('刷新')} icon={<RotateCw />} onClick={() => void load()} />
        {edit && <Button size="small" onClick={edit}>{t('编辑')}</Button>}
      </> : <>
        {problems.length > 0 ? <><span className="pa-error" role="alert">{problems[at].detail}</span>
          {problems.length > 1 && <><IconButton label={t('上一条')} icon={<ChevronUp />} disabled={at === 0} onClick={() => setAt(at - 1)} /><span>{t('{current} / {total}', { current: at + 1, total: problems.length })}</span>
            <IconButton label={t('下一条')} icon={<ChevronDown />} disabled={at === problems.length - 1} onClick={() => setAt(at + 1)} /></>}</>
          : busy ? <span><LoaderCircle className="pa-spin" />{t('整理结束后才能保存')}</span>
          : <Tooltip title={t('每条事实写在 ## 小节下的 “- ” 行里，并带 [src: … | as-of: YYYY-MM-DD]。')}><span tabIndex={0}>{t('格式说明')}</span></Tooltip>}
        <Button type="text" size="small" disabled={saving} onClick={stop}>{t('取消')}</Button>
        <Button size="small" type="primary" loading={saving} onClick={() => void save()}>{t('保存')}</Button>
      </>}</div>}
  </article>;
}

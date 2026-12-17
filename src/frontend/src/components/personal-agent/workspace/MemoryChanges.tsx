import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button, Select, message } from 'antd';
import { ArrowLeft, X } from 'lucide-react';
import { SkeletonLines } from '../../common/LoadState';
import { Blank, IconButton, Row, Split, confirmDanger } from '../../ui';
import { personalApi, errorText, type MemoryPage, type MemoryVersion, type MemoryVersionQuery } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import { lineDiff } from './memoryText';
import { changeText, fileLabel, pageTitle, writerLabel } from './memoryLabels';
import { WRITER_KEYS } from '../../../constants/personalAgent';

export interface ChangeFilter { path?: string; source_id?: string; writer?: string }

const PAGE_SIZE = 30;
/** Unchanged lines kept around a change, so it can be recognised. */
const CONTEXT = 1;

/** A changed line as it reads on the page: without list marks and source notes. */
const plain = (text: string) => text.replace(/^\s*(?:[-*]|#{1,6})\s+/, '').replace(/\s*\[src:[^\]]*\]/g, '');

function Diff({ before, after }: { before: string; after: string }) {
  const lines = useMemo(() => lineDiff(before, after).filter(line => line.kind !== 'same' || line.text.trim()), [before, after]);
  if (!lines.some(line => line.kind !== 'same')) return <p className="pa-muted">{t('内容无变化')}</p>;
  const near = (index: number) => lines.slice(Math.max(0, index - CONTEXT), index + CONTEXT + 1).some(line => line.kind !== 'same');
  const shown: ({ gap: number; end: boolean; start: boolean } | (typeof lines)[number])[] = [];
  let skipped = 0;
  lines.forEach((line, index) => {
    if (line.kind === 'same' && !near(index)) { skipped += 1; return; }
    if (skipped) { shown.push({ gap: skipped, start: skipped === index, end: false }); skipped = 0; }
    shown.push(line);
  });
  if (skipped) shown.push({ gap: skipped, start: false, end: true });
  return <div className="pa-diff" aria-label={t('修改前后对比')}>{shown.map((line, index) => 'gap' in line
    ? <small key={index}>{line.start ? t('上方 {n} 行未改动', { n: line.gap }) : line.end ? t('下方 {n} 行未改动', { n: line.gap }) : t('{n} 行未改动', { n: line.gap })}</small>
    : line.kind === 'del' ? <del key={index}>{plain(line.text)}</del> : line.kind === 'add' ? <ins key={index}>{plain(line.text)}</ins> : <p key={index}>{plain(line.text)}</p>)}</div>;
}

function ChangeView({ item, pages, agentName, onReverted, onOpen, onSource, onBack }: { item: MemoryVersion; pages: MemoryPage[]; agentName: string; onReverted: () => void; onOpen: (path: string) => void; onSource: (id: string) => void; onBack: () => void }) {
  const [detail, setDetail] = useState<MemoryVersion>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const name = fileLabel(item.file, pages);
  useEffect(() => {
    const controller = new AbortController();
    personalApi.memoryVersion(item.id, controller.signal).then(next => { setDetail(next); setError(''); }).catch((exc: unknown) => { if (!controller.signal.aborted) setError(errorText(exc)); });
    return () => controller.abort();
  }, [item.id, attempt]);
  const revert = () => confirmDanger({
    title: item.created ? t('删掉“{name}”？', { name }) : t('撤销“{name}”的这次改动？', { name }),
    content: item.created ? t('此页面由该次修改新建，之后仍可恢复。') : t('恢复到 {time} 之前的内容，之后仍可撤销。', { time: when(item.created_at, true) }),
    okText: item.created ? t('删除') : t('撤销'),
    onOk: async () => { try { await personalApi.revertMemoryVersion(item.id); message.success(t('撤销了')); onReverted(); } catch (exc) { message.error(errorText(exc)); } },
  });
  return <article className="pa-view" aria-label={name}>
    <div className="pa-scroll"><div className="pa-doc">
      <header><IconButton className="pa-back" label={t('返回')} icon={<ArrowLeft />} onClick={onBack} /><h1>{name}</h1></header>
      {error ? <Blank error title={error} action={<Button size="small" onClick={() => setAttempt(value => value + 1)}>{t('重试')}</Button>} /> : !detail ? <SkeletonLines rows={4} /> : <Diff before={detail.before ?? ''} after={detail.after ?? ''} />}
    </div></div>
    <div className="pa-bar" role="status">
      <span>{changeText(item, agentName)}{t('，{time}', { time: when(item.created_at, true) })}</span>
      {item.source_id && <Button type="text" size="small" aria-label={t('筛选来源 {id}', { id: item.source_id })} onClick={() => onSource(item.source_id!)}>{item.source_id}</Button>}
      {!item.deleted && <Button type="text" size="small" onClick={() => onOpen(item.file)}>{item.revertable || item.reverted_by ? t('打开页面') : t('之后已有修改，请编辑页面')}</Button>}
      {item.revertable && <Button size="small" onClick={revert}>{t('撤销')}</Button>}
    </div>
  </article>;
}

interface MemoryChangesProps {
  filter: ChangeFilter;
  onFilter: (filter: ChangeFilter) => void;
  pages: MemoryPage[];
  agentName: string;
  onOpen: (path: string | null) => void;
}

/** The write log: who changed which page and when; each change can be read and taken back. */
export function MemoryChanges({ filter, onFilter, pages, agentName, onOpen }: MemoryChangesProps) {
  const [items, setItems] = useState<MemoryVersion[]>();
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState('');
  const [loadingMore, setLoadingMore] = useState(false);
  const [selected, setSelected] = useState<string>();
  const query = useCallback((n: number): MemoryVersionQuery => ({ ...filter, page: n, page_size: PAGE_SIZE }), [filter]);
  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await personalApi.memoryVersions(query(1), signal);
      if (signal?.aborted) return;
      setItems(data.items ?? []); setHasMore(!!data.has_more); setPage(1); setError('');
    } catch (exc) { if (!signal?.aborted) setError(errorText(exc)); }
  }, [query]);
  useEffect(() => { const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [load]);
  async function more() {
    setLoadingMore(true);
    try {
      const data = await personalApi.memoryVersions(query(page + 1));
      // New changes shift the pages while the owner reads: skip rows already shown.
      setItems(previous => { const seen = new Set((previous ?? []).map(item => item.id)); return [...(previous ?? []), ...(data.items ?? []).filter(item => !seen.has(item.id))]; });
      setHasMore(!!data.has_more); setPage(page + 1);
    } catch (exc) { message.error(t('更早的修改加载失败：{reason}', { reason: errorText(exc) })); }
    finally { setLoadingMore(false); }
  }
  const files = useMemo(() => {
    const list = [...pages.map(item => ({ value: item.path, label: pageTitle(item) })), ...['/workspace/memory/_index.md', '/workspace/USER.md', '/workspace/MEMORY.md'].map(path => ({ value: path, label: fileLabel(path) }))];
    return filter.path && !list.some(option => option.value === filter.path) ? [...list, { value: filter.path, label: fileLabel(filter.path) }] : list;
  }, [pages, filter.path]);
  const filtered = !!(filter.path || filter.writer || filter.source_id);
  const current = items?.find(item => item.id === selected);

  return <Split width={264} list={<nav className="pa-mem-nav" aria-label={t('修改记录')}>
    <div className="pa-mem-filters">
      <Select size="small" variant="borderless" showSearch popupMatchSelectWidth={false} optionFilterProp="label" aria-label={t('哪一页')} value={filter.path || ''}
        options={[{ value: '', label: t('所有页面') }, ...files]} onChange={value => onFilter({ ...filter, path: value || undefined })} />
      <Select size="small" variant="borderless" popupMatchSelectWidth={false} aria-label={t('谁改的')} value={filter.writer || ''}
        options={[{ value: '', label: t('所有人') }, ...WRITER_KEYS.map(key => ({ value: key, label: writerLabel(key, agentName) }))]} onChange={value => onFilter({ ...filter, writer: value || undefined })} />
      {filter.source_id && <span className="pa-chip">{t('来源 {id}', { id: filter.source_id })}<button type="button" className="pa-bare" aria-label={t('清除来源筛选')} onClick={() => onFilter({ ...filter, source_id: undefined })}><X /></button></span>}
    </div>
    {error ? <Blank error title={error} action={<Button size="small" onClick={() => void load()}>{t('重试')}</Button>} />
      : !items ? <SkeletonLines rows={6} />
      : !items.length ? <Blank title={filtered ? t('无符合条件的修改') : t('暂无修改记录')} action={filtered ? <Button size="small" onClick={() => onFilter({})}>{t('清空筛选')}</Button> : undefined} />
      : items.map(item => <Row key={item.id} className="pa-two-line" selected={item.id === current?.id} onClick={() => setSelected(item.id)} end={when(item.created_at)}
        title={<>{fileLabel(item.file, pages)}<small>{changeText(item, agentName)}</small></>} />)}
    {hasMore && !error && <Row muted title={loadingMore ? t('正在加载…') : t('更早的改动')} onClick={() => void more()} />}
  </nav>}>
    {current && <ChangeView key={current.id} item={current} pages={pages} agentName={agentName} onReverted={() => void load()} onOpen={onOpen} onSource={id => onFilter({ source_id: id })} onBack={() => setSelected(undefined)} />}
  </Split>;
}

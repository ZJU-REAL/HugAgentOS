import { useEffect, useMemo, useState } from 'react';
import { Button, Input } from 'antd';
import { LoaderCircle, Search } from 'lucide-react';
import { Row, Section, Split } from '../../ui';
import { useIsMobileViewport } from '../../../hooks/useIsMobileViewport';
import { personalApi, type MemoryLint, type MemoryPage, type MemoryPages, type MemoryVersion } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import type { ChangeFilter } from './MemoryChanges';
import { MemoryPageView } from './MemoryPageView';
import { changeText, fileLabel, pageTitle } from './memoryLabels';
import { blocks, inline } from './memoryText';
import { PAGE_TYPES } from '../../../constants/personalAgent';

interface MemoryWikiProps {
  data: MemoryPages;
  /** The page to show, as /workspace/memory/<slug>.md; null shows where to start. */
  selected: string | null;
  agentName: string;
  lint?: MemoryLint;
  /** Some entries wait for the workspace and will be written later. */
  delayed: boolean;
  onOpen: (path: string | null) => void;
  onChanges: (filter: ChangeFilter) => void;
  onDirty: (dirty: boolean) => void;
  leaving: boolean;
  onLeave: (go: boolean) => void;
  onSaved: () => void;
}

const stateOf = (page: MemoryPage) => page.pending ? t('待整理') : page.moved_to ? t('已合并') : page.status === 'archived' ? t('已归档') : '';

/** The pages grouped by what they are about, and the one being read. */
export function MemoryWiki({ data, selected, agentName, lint, delayed, onOpen, onChanges, onDirty, leaving, onLeave, onSaved }: MemoryWikiProps) {
  const [query, setQuery] = useState('');
  const mobile = useIsMobileViewport();
  const pages = useMemo(() => data.pages || [], [data]);
  const groups = useMemo(() => {
    const text = query.trim().toLowerCase();
    const found = text ? pages.filter(page => [page.name, page.description, ...page.aliases].some(value => value.toLowerCase().includes(text))) : pages;
    const keys = PAGE_TYPES.map(type => type.key);
    // Pages in use first, archived and merged ones last within a group.
    const order = (page: MemoryPage) => Number(page.status === 'archived' || !!page.moved_to);
    return [...PAGE_TYPES, { key: 'other', label: '其他' }].map(type => ({ ...type,
      pages: found.filter(page => type.key === 'other' ? !keys.includes(page.type) : page.type === type.key).sort((a, b) => order(a) - order(b) || pageTitle(a).localeCompare(pageTitle(b))),
    })).filter(group => group.pages.length);
  }, [pages, query]);
  const current = pages.find(page => page.path === selected);

  return <Split width={264} list={<nav className="pa-mem-nav" aria-label={t('记忆页面')}>
    <Input allowClear className="pa-find" prefix={<Search />} aria-label={t('搜索记忆')} placeholder={t('搜索记忆')} value={query} onChange={event => setQuery(event.target.value)} />
    {groups.map(group => <Section key={group.key} title={t(group.label)}>{group.pages.map(page => {
      const state = stateOf(page);
      return <Row key={page.path} title={<span title={page.description || undefined}>{pageTitle(page)}</span>} muted={!!state} end={state || undefined} selected={page.path === selected} onClick={() => onOpen(page.path)} />;
    })}</Section>)}
    {!groups.length && <p className="pa-muted">{t('未找到记忆')}</p>}
  </nav>}>
    {selected ? <MemoryPageView key={selected} path={selected} page={current} pages={pages} busy={data.busy} agentName={agentName}
      onOpen={onOpen} onChanges={onChanges} onDirty={onDirty} leaving={leaving} onLeave={onLeave} onSaved={onSaved} />
      : !mobile && <Overview data={data} pages={pages} agentName={agentName} lint={lint} delayed={delayed} onOpen={onOpen} />}
  </Split>;
}

/** Before a page is picked: what was just written, and what the agent reads first every time. */
function Overview({ data, pages, agentName, lint, delayed, onOpen }: { data: MemoryPages; pages: MemoryPage[]; agentName: string; lint?: MemoryLint; delayed: boolean; onOpen: (path: string) => void }) {
  const [recent, setRecent] = useState<MemoryVersion[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    personalApi.memoryVersions({ page: 1, page_size: 12 }, controller.signal).then(result => setRecent(result.items)).catch(() => undefined);
    return () => controller.abort();
  }, [data]);
  const latest = recent.filter((item, index) => !item.deleted && !item.reverted_by && pages.some(page => page.path === item.file) && recent.findIndex(other => other.file === item.file) === index).slice(0, 4);
  const start = blocks(data.where_to_start || '').map(block => {
    const parts = 'text' in block ? inline(block.text) : [];
    const link = parts.find(part => part.kind === 'link');
    const page = link?.kind === 'link' ? pages.find(item => item.name === link.slug) : undefined;
    const note = parts.flatMap(part => 'text' in part ? [part.text] : []).join('').replace(/^[\s:：—–-]+/, '').trim();
    return { page, note };
  }).filter(item => item.page || item.note);
  return <div className="pa-scroll"><div className="pa-doc">
    {data.busy && <p className="pa-note" role="status"><LoaderCircle className="pa-spin" />{t('正在整理，结束后才能保存')}</p>}
    {delayed && <p className="pa-note" role="status">{t('部分记忆等待写入，恢复后自动补写')}</p>}
    {!!lint?.findings?.length && <section><h2>{t('检查出来的')}</h2>{lint.findings.map((finding, index) => <div className="pa-mem-line" key={index}><span>{finding.detail}</span>
      <Button size="small" type={finding.level === 'block' ? 'default' : 'text'} onClick={() => onOpen(finding.path.startsWith('/') ? finding.path : '/workspace/' + finding.path)}>{finding.level === 'block' ? t('修改') : t('打开')}</Button></div>)}</section>}
    {latest.length > 0 && <section><h2>{t('最近记录')}</h2>{latest.map(item => <button type="button" className="pa-mem-line" key={item.id} onClick={() => onOpen(item.file)}>
      <b>{fileLabel(item.file, pages)}</b><span>{changeText(item, agentName)}</span><small>{when(item.created_at)}</small></button>)}</section>}
    {start.length > 0 && <section><h2>{t('{name} 优先读取的页面', { name: agentName })}</h2>{start.map(({ page, note }, index) => page
      ? <button type="button" className="pa-mem-line" key={index} onClick={() => onOpen(page.path)}><b>{pageTitle(page)}</b><span>{note || page.description}</span></button>
      : <p key={index}>{note}</p>)}</section>}
    {!latest.length && !start.length && <p className="pa-muted">{t('请从左侧选择页面')}</p>}
  </div></div>;
}

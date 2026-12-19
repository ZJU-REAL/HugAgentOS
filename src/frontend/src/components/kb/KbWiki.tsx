import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button, Checkbox, Dropdown, Input, message } from 'antd';
import { ArrowLeft, ChevronDown, Maximize2, RefreshCw, Search, X } from 'lucide-react';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { getWikiGraph, getWikiPage, getWikiStats, searchWikiPages, getWikiFolders, getWikiPages } from '../../api';
import { t, tCtx } from '../../i18n';
import { type KBItem, type WikiGraphData, type WikiGraphNode, type WikiPageBrief, type WikiPageDetail, type WikiStats, type WikiFolder } from '../../types';
import { Blank, FrameTop, IconButton, List, Page, Row, Section, Split, ListSkeleton } from '../ui';
import { ConceptGraph, type ConceptGraphHandle } from './ConceptGraph';
import { WikiArticle, WikiOverview, WikiSummaries } from './WikiReader';
import { wikiTypeLabel } from './kbModel';
import { WIKI_KNOWLEDGE_TYPES } from '../../constants/knowledge';

const KNOWLEDGE_TYPES = WIKI_KNOWLEDGE_TYPES.join(',');
// 默认 40：这个量级标签还读得出；再多就只适合看整体形态了
const BUDGETS = [40, 80, 140];
const GRAPH_TYPES = [{ key: 'concept', label: tCtx('wiki', '概念') }, { key: 'entity', label: t('实体') }, { key: 'synthesis', label: t('综述') }, { key: 'summary', label: t('摘要') }];

interface KbWikiProps {
  item: KBItem;
  view: 'wiki' | 'graph';
  width: number;
  /** 顶条上的「文档 / Wiki / 图谱」和右侧工具 */
  tabs: ReactNode;
  tools: ReactNode;
  onView: (view: 'wiki' | 'graph') => void;
  onBack: () => void;
}

export function KbWiki({ item, view, width, tabs, tools, onView, onBack }: KbWikiProps) {
  const [stats, setStats] = useState<WikiStats | null>(null);
  /** 空 = 全部；summary = 文档摘要；其余是页面 slug */
  const [place, setPlace] = useState<{ kind: 'all' | 'summary' | 'page'; slug: string }>({ kind: 'all', slug: '' });
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState<string | null>(null);
  const [hits, setHits] = useState<WikiPageBrief[] | null>(null);
  useEffect(() => {
    let active = true;
    getWikiStats(item.id).then(value => { if (active) setStats(value); }, () => undefined);
    return () => { active = false; };
  }, [item.id, revision]);
  const keyword = query?.trim() ?? '';
  useResetOnChange([item.id, keyword], () => setHits(null));
  useEffect(() => {
    if (!keyword) return;
    let active = true;
    const timer = setTimeout(() => void searchWikiPages(item.id, keyword, 40).then(value => { if (active) setHits(value.pages); }, reason => message.error(String(reason))), 300);
    return () => { active = false; clearTimeout(timer); };
  }, [item.id, keyword]);

  // ── 图谱 ──
  const [graph, setGraph] = useState<WikiGraphData | null>(null);
  const [graphError, setGraphError] = useState(false);
  const [center, setCenter] = useState('');
  const [budget, setBudget] = useState(BUDGETS[0]);
  const [types, setTypes] = useState<string[]>(GRAPH_TYPES.map(type => type.key));
  const [node, setNode] = useState<WikiGraphNode | null>(null);
  const [detail, setDetail] = useState<WikiPageDetail | null>(null);
  const graphRef = useRef<ConceptGraphHandle>(null);
  useResetOnChange([item.id, view, center, budget, revision], () => { if (view === 'graph') { setGraph(null); setGraphError(false); } });
  useEffect(() => {
    if (view !== 'graph') return;
    let active = true;
    getWikiGraph(item.id, center ? { mode: 'ego', center, depth: 1, limit: budget } : { mode: 'overview', limit: budget })
      .then(value => { if (active) setGraph(value); }, () => { if (active) setGraphError(true); });
    return () => { active = false; };
  }, [item.id, view, center, budget, revision]);
  useResetOnChange([item.id, node], () => setDetail(null));
  useEffect(() => {
    if (!node) return;
    let active = true;
    getWikiPage(item.id, node.slug).then(value => { if (active) setDetail(value); }, () => undefined);
    return () => { active = false; };
  }, [item.id, node]);
  const shownGraph = useMemo<WikiGraphData | null>(() => {
    if (!graph) return null;
    const known = new Set(GRAPH_TYPES.map(type => type.key));
    const nodes = graph.nodes.filter(entry => !known.has(entry.page_type) || types.includes(entry.page_type));
    const keep = new Set(nodes.map(entry => entry.slug));
    return { ...graph, nodes, edges: graph.edges.filter(edge => keep.has(edge.source) && keep.has(edge.target)) };
  }, [graph, types]);
  const neighbours = useMemo(() => {
    if (!graph || !node) return [];
    const linked = new Set(graph.edges.flatMap(edge => edge.source === node.slug ? [edge.target] : edge.target === node.slug ? [edge.source] : []));
    return graph.nodes.filter(entry => linked.has(entry.slug)).sort((a, b) => (b.link_count || 0) - (a.link_count || 0));
  }, [graph, node]);

  const open = useCallback((slug: string) => {
    setPlace({ kind: 'page', slug });
    onView('wiki');
    setQuery(null);
  }, [onView]);
  const refresh = () => setRevision(value => value + 1);
  const knowledge = stats ? WIKI_KNOWLEDGE_TYPES.reduce((sum, type) => sum + (stats.pages_by_type[type] || 0), 0) : undefined;

  const list = <Page className="jx-spacePage jx-kbSide">
    <header className="jx-kbSideHead">
      <IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} />
      <strong title={item.name}>{item.name}</strong>
      {node && view === 'graph' ? <IconButton label={t('关闭')} icon={<X />} onClick={() => setNode(null)} />
        : <IconButton label={t('搜索')} icon={query === null ? <Search /> : <X />} onClick={() => setQuery(query === null ? '' : null)} />}
    </header>
    {node && view === 'graph' ? <section className="jx-wikiNode">
      <h1>{node.title}</h1>
      {detail?.summary && <p>{detail.summary}</p>}
      <div><Button type="primary" size="small" onClick={() => open(node.slug)}>{t('查看全文')}</Button>
        <Button size="small" disabled={center === node.slug} onClick={() => setCenter(node.slug)}>{t('展开关联节点')}</Button></div>
      <Section title={t('关联 {n} 个', { n: node.link_count ?? neighbours.length })}><List>{neighbours.slice(0, 30).map(entry => <Row key={entry.slug} title={entry.title}
        end={entry.link_count ?? 0} onClick={() => setNode(entry)} />)}</List></Section>
    </section> : query !== null ? <>
      <Input autoFocus prefix={<Search />} value={query} placeholder={t('搜索 Wiki')} aria-label={t('搜索 Wiki')} onChange={event => setQuery(event.target.value)} />
      {hits && (hits.length ? <List>{hits.map(hit => <Row key={hit.slug} title={hit.title} end={wikiTypeLabel(hit.page_type, hit.type_label)} onClick={() => open(hit.slug)} />)}</List>
        : <Blank inline title={t('未找到“{name}”相关页面', { name: keyword })} />)}
    </> : <>
      <List><Row title={t('全部')} end={knowledge?.toLocaleString()} selected={view === 'wiki' && place.kind === 'all'} onClick={() => { setPlace({ kind: 'all', slug: '' }); onView('wiki'); }} /></List>
      <WikiTree key={`${item.id}:${revision}`} kbId={item.id} pageTypes={KNOWLEDGE_TYPES} activeSlug={place.slug} onSelectPage={open} />
      {!!stats?.pages_by_type.summary && <List><Row title={t('文档摘要')} end={stats.pages_by_type.summary.toLocaleString()} selected={view === 'wiki' && place.kind === 'summary'}
        onClick={() => { setPlace({ kind: 'summary', slug: '' }); onView('wiki'); }} /></List>}
    </>}
  </Page>;

  return <Split width={width} list={list}>
    <FrameTop offset={width} onBack={onBack}>
      {tabs}
      {view === 'graph' ? <>
        {center && <Button type="text" size="small" onClick={() => setCenter('')}>{t('返回全局')}</Button>}
        <Dropdown trigger={['click']} menu={{ items: [
          ...BUDGETS.map(count => ({ key: String(count), label: t('{n} 个节点', { n: count }), onClick: () => setBudget(count) })),
          { type: 'divider' }, ...GRAPH_TYPES.map(type => ({ key: type.key, label: <Checkbox checked={types.includes(type.key)}>{type.label}</Checkbox>,
            onClick: () => setTypes(value => value.includes(type.key) ? value.filter(key => key !== type.key) : [...value, type.key]) })),
        ], selectedKeys: [String(budget)] }}><Button type="text" size="small">{t('显示 {n} 个节点', { n: budget })}<ChevronDown /></Button></Dropdown>
        <IconButton label={t('适应屏幕')} icon={<Maximize2 />} onClick={() => graphRef.current?.fitToView()} />
      </> : <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={refresh} />}
      {tools}
    </FrameTop>
    {view === 'graph' ? <div className="jx-wikiGraph" aria-busy={!graph && !graphError}>
      {graphError ? <Blank inline error title={t('图谱加载失败')} onRetry={refresh} />
        : !shownGraph ? <Blank inline title={t('加载中')} />
        : shownGraph.nodes.length ? <ConceptGraph ref={graphRef} data={shownGraph} selectedSlug={node?.slug} onSelectNode={setNode}
          onExpandNode={entry => setCenter(entry.slug)} onClearSelect={() => setNode(null)} />
        : <Blank inline title={t('暂无图谱数据')} />}
    </div> : <div className="jx-wikiReader" key={`${place.kind}:${place.slug}:${revision}`}>
      {place.kind === 'page' ? <WikiArticle kbId={item.id} slug={place.slug} onOpen={open} />
        : place.kind === 'summary' ? <WikiSummaries kbId={item.id} onOpen={open} /> : <WikiOverview kbId={item.id} onOpen={open} />}
    </div>}
  </Split>;
}

interface FolderContent { folders: WikiFolder[]; pages: WikiPageBrief[]; total: number }

interface WikiTreeProps {
  kbId: string;
  /** 逗号分隔的页面类型，决定这棵树统计与展示哪些页 */
  pageTypes: string;
  activeSlug: string | null;
  onSelectPage: (slug: string) => void;
}

/** Wiki 目录：展开才加载下一层。换库由调用方通过 key 重挂载。 */
function WikiTree({ kbId, pageTypes, activeSlug, onSelectPage }: WikiTreeProps) {
  const [roots, setRoots] = useState<WikiFolder[] | null>(null);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const [loaded, setLoaded] = useState<Record<string, FolderContent>>({});
  useEffect(() => {
    let active = true;
    getWikiFolders(kbId, '', pageTypes).then(list => { if (active) setRoots(list); }, () => { if (active) setRoots([]); });
    return () => { active = false; };
  }, [kbId, pageTypes]);

  const load = useCallback(async (folder: WikiFolder, path: string[]) => {
    const [folders, pages] = await Promise.all([
      folder.has_children ? getWikiFolders(kbId, folder.id, pageTypes) : [],
      getWikiPages(kbId, { pageType: pageTypes, categoryPath: path.join('/'), categoryDepth: path.length, pageSize: 100 }),
    ]);
    setLoaded(value => ({ ...value, [folder.id]: { folders, pages: pages.pages, total: pages.total } }));
  }, [kbId, pageTypes]);
  const toggle = (folder: WikiFolder, path: string[]) => {
    const opening = !open.has(folder.id);
    setOpen(value => { const next = new Set(value); if (opening) next.add(folder.id); else next.delete(folder.id); return next; });
    if (opening && !loaded[folder.id]) void load(folder, path).catch(() => setLoaded(value => ({ ...value, [folder.id]: { folders: [], pages: [], total: 0 } })));
  };

  const branch = (folder: WikiFolder, parents: string[]): ReactNode => {
    const path = [...parents, folder.name];
    const content = open.has(folder.id) ? loaded[folder.id] : undefined;
    return <div key={folder.id}>
      <Row title={folder.name} end={folder.page_count} onClick={() => toggle(folder, path)} />
      {open.has(folder.id) && <div className="jx-wikiBranch">
        {!content ? <ListSkeleton rows={2} /> : <>
          {content.folders.map(child => branch(child, path))}
          {content.pages.map(page => <Row key={page.slug} title={page.title} selected={page.slug === activeSlug} onClick={() => onSelectPage(page.slug)} />)}
          {content.total > content.pages.length && <Row muted title={t('还有 {n} 页，请使用搜索', { n: content.total - content.pages.length })} />}
        </>}
      </div>}
    </div>;
  };
  return roots ? <List>{roots.map(folder => branch(folder, []))}</List> : <ListSkeleton />;
}

import { useEffect, useMemo, useState } from 'react';
import { Button, Input, Pagination } from 'antd';
import { ArrowLeft, ExternalLink, Link, Search, X } from 'lucide-react';
import { DockButton, DockGroup, DockSlot, ViewerLoading, ViewerMessage } from '../../components/file/viewer';
import { IconButton } from '../../components/ui';
import { t } from '../../i18n';
import { fillTemplate, resolveText } from '../i18n';
import { readArray, readNumber, readRecord, readRecords, readText } from '../pointer';
import { usableActions, type ViewContext, type ViewProps } from '../ViewProps';
import type { ChildViewSpec, ViewAction } from '../types';
import { InlineActions, RawValue } from './shared';
import { formatNumber } from './svg/primitives';

interface TreeNode {
  id: string;
  label: string;
  nodeId: string;
  /** Declared record count; a branch without one adds up its children. */
  count?: number;
  raw: Record<string, unknown>;
  children: TreeNode[];
}

/** Walk the payload into a tree using the manifest's pointers. */
function buildTree(data: unknown, map: Record<string, unknown>, maxLevels: number): TreeNode | null {
  const visit = (record: Record<string, unknown>, level: number, path: string): TreeNode | null => {
    const label = readText(record, map.label);
    if (!label) return null;
    const children = (level < maxLevels ? readArray(record, map.children) : [])
      .filter((child): child is Record<string, unknown> => child !== null && typeof child === 'object' && !Array.isArray(child))
      .map((child, index) => visit(child, level + 1, `${path}.${index}`))
      .filter((child): child is TreeNode => child !== null);
    const declared = readNumber(record, map.badge);
    const total = children.reduce((sum, child) => sum + (child.count ?? 0), 0);
    return { id: path, label, nodeId: readText(record, map.node_id), count: declared ?? (total || undefined), raw: record, children };
  };
  const root = readRecord(data, map.root);
  return Object.keys(root).length ? visit(root, 1, 'root') : null;
}

/** The branch with only the nodes (and their ancestors) whose name contains the keyword. */
function filterTree(node: TreeNode, keyword: string): TreeNode | null {
  if (node.label.toLowerCase().includes(keyword)) return node;
  const children = node.children.map(child => filterTree(child, keyword)).filter((child): child is TreeNode => child !== null);
  return children.length ? { ...node, children } : null;
}

function TreeRecords({ node, action, ctx }: { node: TreeNode; action: ViewAction; ctx: ViewContext }) {
  const { outcome } = ctx;
  const map = (action.result?.map ?? {}) as Record<string, unknown>;
  const data = outcome?.status === 'success' ? outcome.data : null;
  const records = data ? readRecords(data, map.items) : [];
  const total = (data ? readNumber(data, map.total) : undefined) ?? node.count;
  const page = (data ? readNumber(data, map.page) : undefined) ?? outcome?.page ?? 1;
  const pageSize = (data ? readNumber(data, map.page_size) : undefined) ?? action.result?.page_size ?? 10;
  const pages = (data ? readNumber(data, map.total_pages) : undefined) ?? 0;
  const subs: unknown[] = Array.isArray(map.sub) ? map.sub : map.sub ? [map.sub] : [];
  const columns = (action.result?.columns ?? []).map(column => resolveText(column));
  const load = (next: number) => ctx.runAction?.(action, { node: node.raw }, { page: next });
  /** Manifest wording first, host default second. */
  const text = (key: string, fallback: string, vars?: Record<string, unknown>) => {
    const declared = resolveText(action.result?.texts?.[key]) || fallback;
    return vars ? fillTemplate(declared, vars) : declared;
  };

  return <section className="jx-tree-records" aria-label={`${node.label} · ${resolveText(action.label, action.id)}`} aria-live="polite">
    <header><h1>{node.label}</h1>{total !== undefined && <small>{text('total', t('{n} 条'), { n: total })}</small>}</header>
    {!outcome || outcome.status === 'loading' ? <ViewerLoading text={text('loading', t('正在加载'))} />
      : outcome.status === 'error' ? <ViewerMessage download={false} text={outcome.error || t('加载失败')}><Button size="small" onClick={() => load(page)}>{t('重新加载')}</Button></ViewerMessage>
        : records.length === 0 ? <ViewerMessage download={false} text={text('empty', t('暂无记录'))} />
          : <div className="jx-tree-table"><table>
            {columns.length > 0 && <thead><tr>{columns.map(column => <th key={column}>{column}</th>)}</tr></thead>}
            <tbody>{records.map((record, index) => {
              const name = readText(record, map.title);
              const link = readText(record, map.link);
              const tags = readArray(record, map.tags).map(String).filter(Boolean);
              return <tr key={`${name}-${index}`}>
                <td>
                  {link ? <a href={link} target="_blank" rel="noopener noreferrer" aria-label={t('在新窗口查看{name}详情', { name })}>{name}<ExternalLink /></a> : name}
                  <small>{subs.map(spec => readText(record, spec)).filter(Boolean).join(' · ') || text('sub_empty', '')}</small>
                </td>
                <td title={tags.join('、')}>{tags.slice(0, 2).join('、')}{tags.length > 2 && t('等 {n} 项', { n: tags.length })}</td>
                <td>{readText(record, map.region)}</td>
              </tr>;
            })}</tbody>
          </table></div>}
    {pages > 1 && <Pagination size="small" align="center" current={page} pageSize={pageSize} total={total ?? 0} showSizeChanger={false} onChange={load} />}
  </section>;
}

export function GalleryView({ data, map, actions, ctx }: ViewProps) {
  const items = readRecords(data, map.items);
  if (items.length === 0) return <div className="jx-pv-empty">{t('暂无条目')}</div>;
  const itemActions = usableActions(actions, 'item', ctx.toolName);

  return (
    <div className="jx-pv-gallery">
      {items.map((item, index) => {
        const title = readText(item, map.title) || t('第 {n} 项', { n: index + 1 });
        const description = readText(item, map.description);
        const icon = readText(item, map.icon);
        const badge = readText(item, map.badge);
        return (
          <div className="jx-pv-card" key={index}>
            <div className="jx-pv-cardHead">
              {icon
                ? <img className="jx-pv-cardIcon" src={icon} alt="" loading="lazy" />
                : <span className="jx-pv-cardIcon jx-pv-cardIcon--text">{title.slice(0, 1)}</span>}
              <button
                type="button"
                className="jx-pv-cardTitle"
                onClick={() => ctx.openDetail?.(title, <RawValue value={item} expanded />)}
              >
                {title}
              </button>
              {badge && <span className="jx-pv-cardBadge">{badge}</span>}
            </div>
            {description && <p className="jx-pv-cardDesc">{description}</p>}
            {itemActions.length > 0 && (
              <div className="jx-pv-cardActions">
                <InlineActions actions={itemActions} item={item} ctx={ctx} />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return '';
  }
}

export function LinkCardView({ data, map }: ViewProps) {
  const url = readText(data, map.url);
  if (!url) return <div className="jx-pv-empty">{t('暂无链接')}</div>;
  const title = readText(data, map.title) || hostOf(url) || url;
  const description = readText(data, map.description);

  return (
    <a className="jx-pv-linkCard" href={url} target="_blank" rel="noopener noreferrer">
      <Link />
      <span className="jx-pv-linkBody">
        <strong>{title}</strong>
        {description && <small>{description}</small>}
        <span className="jx-pv-linkHost">{hostOf(url) || url}</span>
      </span>
      <ExternalLink className="jx-pv-linkGo" />
    </a>
  );
}

function tone(status: string): string {
  if (/运行|active|running|已启用|成功|success/i.test(status)) return 'ok';
  if (/暂停|paused|停用|disabled/i.test(status)) return 'muted';
  if (/失败|error|异常|failed/i.test(status)) return 'error';
  if (/等待|pending|排队|queued/i.test(status)) return 'pending';
  return '';
}

export function StatusListView({ data, map, actions, ctx }: ViewProps) {
  const items = readRecords(data, map.items);
  if (items.length === 0) return <div className="jx-pv-empty">{t('暂无记录')}</div>;
  const itemActions = usableActions(actions, 'item', ctx.toolName);

  return (
    <ul className="jx-pv-statusList">
      {items.map((item, index) => {
        const title = readText(item, map.title) || t('第 {n} 条', { n: index + 1 });
        const status = readText(item, map.status);
        const description = readText(item, map.description);
        const time = readText(item, map.time);
        return (
          <li className="jx-pv-statusRow" key={index}>
            <span className={`jx-pv-statusDot ${tone(status)}`} aria-hidden="true" />
            <div className="jx-pv-statusMain">
              <button
                type="button"
                className="jx-pv-statusTitle"
                onClick={() => ctx.openDetail?.(title, <RawValue value={item} expanded />)}
              >
                {title}
              </button>
              {description && <span className="jx-pv-statusDesc">{description}</span>}
            </div>
            {status && <span className={`jx-pv-statusTag ${tone(status)}`}>{status}</span>}
            {time && <time className="jx-pv-statusTime">{time}</time>}
            <InlineActions actions={itemActions} item={item} ctx={ctx} />
          </li>
        );
      })}
    </ul>
  );
}

export function TabsView({ data, map, ctx }: ViewProps) {
  const specs = (Array.isArray(map.tabs) ? map.tabs : []) as ChildViewSpec[];
  const usable = specs.filter((spec) => spec && spec.view);
  const [active, setActive] = useState(0);

  if (usable.length === 0 || !ctx.renderChild) {
    return <div className="jx-pv-empty">{t('暂无内容')}</div>;
  }

  const current = usable[Math.min(active, usable.length - 1)];

  return (
    <div className="jx-pv-tabs">
      <div className="jx-pv-tabBar" role="tablist">
        {usable.map((spec, index) => (
          <button
            type="button"
            key={index}
            role="tab"
            aria-selected={index === active}
            className={`jx-pv-tab${index === active ? ' is-active' : ''}`}
            onClick={() => setActive(index)}
          >
            {resolveText(spec.label, t('第 {n} 页', { n: index + 1 }))}
          </button>
        ))}
      </div>
      <div className="jx-pv-tabPanel" role="tabpanel">
        {ctx.renderChild(
          { view: current.view!, map: current.map, actions: current.actions },
          data,
        )}
      </div>
    </div>
  );
}

interface Span {
  name: string;
  duration: number;
  status: string;
  raw: Record<string, unknown>;
  depth: number;
}

const MAX_DEPTH = 8;

/** Accept either an explicit `depth` per row, or nested `children`. */
function flatten(
  rows: Array<Record<string, unknown>>,
  map: Record<string, unknown>,
  depth: number,
  out: Span[],
): void {
  if (depth > MAX_DEPTH) return;
  for (const row of rows) {
    const declaredDepth = readNumber(row, map.depth);
    out.push({
      name: readText(row, map.name) || t('未命名调用'),
      duration: readNumber(row, map.duration_ms) ?? 0,
      status: readText(row, map.status),
      raw: row,
      depth: declaredDepth !== undefined ? Math.min(MAX_DEPTH, Math.max(0, declaredDepth)) : depth,
    });
    const children = readArray(row, map.children).filter(
      (child): child is Record<string, unknown> =>
        child !== null && typeof child === 'object' && !Array.isArray(child),
    );
    if (children.length > 0) flatten(children, map, depth + 1, out);
  }
}

export function TraceView({ data, map, ctx }: ViewProps) {
  const rows = readRecords(data, map.items);
  if (rows.length === 0) return <div className="jx-pv-empty">{t('暂无调用链')}</div>;

  const spans: Span[] = [];
  flatten(rows, map, 0, spans);
  const maxDuration = Math.max(...spans.map((span) => span.duration), 1);

  return (
    <ul className="jx-pv-trace">
      {spans.map((span, index) => (
        <li
          className={`jx-pv-traceRow${/失败|error/i.test(span.status) ? ' is-error' : ''}`}
          key={index}
          style={{ paddingLeft: 8 + span.depth * 18 }}
        >
          <button
            type="button"
            className="jx-pv-traceName"
            onClick={() => ctx.openDetail?.(span.name, <RawValue value={span.raw} expanded />)}
            title={span.name}
          >
            {span.name}
          </button>
          <span className="jx-pv-traceTrack">
            <span
              className="jx-pv-traceFill"
              style={{ width: `${Math.max(1, (span.duration / maxDuration) * 100)}%` }}
            />
          </span>
          {span.duration > 0 && <span className="jx-pv-traceMs">{formatNumber(span.duration)}ms</span>}
          {span.status && <span className="jx-pv-traceStatus">{span.status}</span>}
        </li>
      ))}
    </ul>
  );
}

const DEFAULT_MAX_LEVELS = 4;

function maxCount(nodes: TreeNode[]): number {
  return nodes.reduce((best, node) => Math.max(best, node.count ?? 0), 0);
}

export function TreeGraphView({ data, map, actions, ctx }: ViewProps) {
  const [openId, setOpenId] = useState<string | null>(null);
  const [record, setRecord] = useState<TreeNode | null>(null);
  const [searching, setSearching] = useState(false);
  const [keyword, setKeyword] = useState('');

  const maxLevels = Number(ctx.options?.max_levels ?? DEFAULT_MAX_LEVELS) || DEFAULT_MAX_LEVELS;
  const tree = useMemo(() => buildTree(data, map, maxLevels), [data, map, maxLevels]);
  const title = readText(data, map.title) || tree?.label || ctx.viewTitle || '';
  const metrics = useMemo(() => Object.entries(map.metrics ? readRecord(data, map.metrics) : {})
    .filter((entry): entry is [string, string | number] => (typeof entry[1] === 'number' && Number.isFinite(entry[1])) || (typeof entry[1] === 'string' && !!entry[1].trim())),
  [data, map.metrics]);

  // 页签名先用工具入参占位，结果解析出真正的标题后回写。
  const setTitle = ctx.setTitle;
  useEffect(() => { if (title) setTitle?.(title); }, [title, setTitle]);

  if (!tree) return <ViewerMessage download={false} text={String(ctx.options?.empty_text ?? '') || t('暂无内容')} />;

  const drill = usableActions(actions, 'node', ctx.toolName)[0] ?? null;
  const shown = keyword.trim() ? filterTree(tree, keyword.trim().toLowerCase()) : tree;
  // A flat tree has no second level to put under its columns; then the root is the only column.
  const layered = tree.children.some(child => child.children.length > 0);
  const columns = !shown ? [] : layered ? shown.children : [shown];
  const largest = maxCount(columns.flatMap(column => column.children));

  const open = (node: TreeNode) => {
    if (node.children.length) { setOpenId(current => (current === node.id ? null : node.id)); return; }
    if (!drill || !node.nodeId) return;
    setRecord(node);
    ctx.runAction?.(drill, { node: node.raw }, { page: 1 });
  };
  const closeRecords = () => { setRecord(null); ctx.closeOutcome?.(); };

  const row = (node: TreeNode, depth = 0) => {
    const usable = node.children.length > 0 || (!!drill && !!node.nodeId);
    const expanded = openId === node.id || (!!keyword.trim() && node.children.length > 0)
      || (!!openId && openId.startsWith(node.id + '.'));
    return <li key={node.id} role="treeitem" aria-expanded={node.children.length ? expanded : undefined} aria-selected={record?.id === node.id}>
      <button type="button" className={`jx-tree-row${expanded || record?.id === node.id ? ' is-on' : ''}`} disabled={!usable}
        style={depth ? { paddingLeft: 12 + depth * 16 } : undefined} onClick={() => open(node)}>
        <span title={node.label}>{node.label}</span>{node.count !== undefined && <small>{node.count.toLocaleString()}</small>}
        {depth === 0 && largest > 0 && <i><b style={{ width: `${Math.max(2, (node.count ?? 0) / largest * 100)}%` }} /></i>}
      </button>
      {expanded && <ul role="group">{node.children.map(child => row(child, depth + 1))}</ul>}
    </li>;
  };

  return <div className={`jx-tree${record ? ' has-records' : ''}`}>
    <div className="jx-tree-main">
      <h1>{title || ctx.viewTitle}</h1>
      {!shown && <p>{t('未找到“{name}”', { name: keyword.trim() })}</p>}
      <div className="jx-tree-columns" role="tree" aria-label={title}>
        {columns.map(column => <section key={column.id}>
          <header><h2 title={column.label}>{column.label}</h2>{column.count !== undefined && <small>{column.count.toLocaleString()}</small>}</header>
          <ul role="group">{column.children.length ? column.children.map(child => row(child)) : row(column)}</ul>
        </section>)}
      </div>
    </div>
    {record && drill && <TreeRecords key={record.id} node={record} action={drill} ctx={ctx} />}
    <DockSlot>
      {record && <DockGroup><DockButton icon={<ArrowLeft />} aria-label={t('返回图谱')} onClick={closeRecords}>{title || t('图谱')}</DockButton></DockGroup>}
      {metrics.length > 0 && !record && <DockGroup label={t('关键指标')}>{metrics.map(([label, value]) =>
        <span key={label} className="jx-dock-note">{label} {typeof value === 'number' ? value.toLocaleString() : value}</span>)}</DockGroup>}
      <DockGroup>{searching
        ? <Input size="small" autoFocus variant="borderless" className="jx-archive-search" value={keyword} prefix={<Search />} placeholder={t('查找')} aria-label={t('查找')}
          onChange={event => setKeyword(event.target.value)}
          suffix={<X role="button" aria-label={t('关闭查找')} onClick={() => { setKeyword(''); setSearching(false); }} />} />
        : <IconButton label={t('查找')} icon={<Search />} onClick={() => setSearching(true)} />}</DockGroup>
    </DockSlot>
  </div>;
}

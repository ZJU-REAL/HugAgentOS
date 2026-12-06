/**
 * Layered hierarchy: the first level as columns, the second as rows sized by how many records
 * they hold, anything deeper listed under the row it belongs to. A leaf opens its records beside
 * the tree. Fields, wording and the drill action all come from the plugin's declaration.
 */
import { useEffect, useMemo, useState } from 'react';
import { Input } from 'antd';
import { ArrowLeft, Search, X } from 'lucide-react';

import { DockButton, DockGroup, DockSlot, ViewerMessage } from '../../../components/file/viewer';
import { IconButton } from '../../../components/ui';
import { t } from '../../../i18n';
import { readRecord, readText } from '../../pointer';
import { usableActions, type ViewProps } from '../../ViewProps';
import { buildTree, filterTree, type TreeNode } from './treeData';
import { TreeRecords } from './TreeRecords';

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

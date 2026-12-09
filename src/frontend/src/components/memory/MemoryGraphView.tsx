import { useCallback, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button, Dropdown } from 'antd';
import { ListFilter, Maximize2, RefreshCw, X } from 'lucide-react';
import { ConceptGraph, type ConceptGraphHandle } from '../kb/ConceptGraph';
import { t } from '../../i18n';
import type { MemoryGraphRelation, WikiGraphNode } from '../../types';
import { Blank, IconButton, Page, SearchAction } from '../ui';
import { buildEntityStats, buildGraphData, type MemoryEntityRole } from './memoryGraphModel';

interface MemoryGraphViewProps {
  relations: MemoryGraphRelation[];
  enabled: boolean;
  onReload: () => Promise<void>;
  /** 列表 / 图谱切换和更多菜单 */
  tools: ReactNode;
}

const SHOW: { key: MemoryEntityRole | 'all'; label: string }[] = [
  { key: 'all', label: '全部' }, { key: 'hub', label: '最常提到的' }, { key: 'subject', label: '人和事' }, { key: 'object', label: '其他关联' },
];

/** 图谱：记住的人和事是点，关系是带名字的线；点一个看它和谁有关。 */
export function MemoryGraphView({ relations, enabled, onReload, tools }: MemoryGraphViewProps) {
  const [selected, setSelected] = useState('');
  const [show, setShow] = useState<MemoryEntityRole | 'all'>('all');
  const [query, setQuery] = useState('');
  const graphRef = useRef<ConceptGraphHandle>(null);
  const text = query.trim().toLowerCase();
  const matched = useMemo(() => text ? relations.filter(r => (r.source + '\n' + r.target).toLowerCase().includes(text)) : relations, [relations, text]);
  const stats = useMemo(() => buildEntityStats(relations), [relations]);
  const graph = useMemo(() => buildGraphData(stats, matched, show === 'all' ? undefined : show), [stats, matched, show]);
  const related = selected ? relations.filter(r => r.source === selected || r.target === selected) : [];
  const select = useCallback((node: WikiGraphNode) => setSelected(node.slug), []);
  const clear = useCallback(() => setSelected(''), []);
  const ready = enabled && relations.length > 0;

  return <div className="jx-split jx-memGraph">
    <Page width="full" title={t('记忆管理')} actions={<>
      {ready && <>
        <SearchAction value={query} onChange={setQuery} placeholder={t('搜索实体')} />
        <Dropdown trigger={['click']} menu={{ selectable: true, selectedKeys: [show], items: SHOW.map(item => ({ key: item.key, label: t(item.label) })), onClick: ({ key }) => setShow(key as MemoryEntityRole | 'all') }}>
          <Button type="text" shape="circle" className={'jx-iconBtn' + (show === 'all' ? '' : ' is-on')} aria-label={t('显示什么')} icon={<ListFilter />} />
        </Dropdown>
        <IconButton label={t('适应屏幕')} icon={<Maximize2 />} onClick={() => graphRef.current?.fitToView()} />
        <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => void onReload()} />
      </>}
      {tools}</>}>
      {!enabled ? <Blank title={t('图谱记忆未启用，请联系管理员')} />
        : !relations.length ? <Blank title={t('暂无关系')} />
        : !graph.nodes.length ? (text ? <Blank title={t('图谱中未找到“{query}”', { query })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} />
          : <Blank title={t('暂无此类')} action={<Button size="small" onClick={() => setShow('all')}>{t('显示全部')}</Button>} />)
        : <div className="jx-memGraphStage"><ConceptGraph ref={graphRef} data={graph} selectedSlug={selected || undefined} showEdgeLabels onSelectNode={select} onClearSelect={clear} /></div>}
    </Page>
    {selected && related.length > 0 && <aside className="jx-memGraphSide" aria-label={selected}>
      <header><h2>{selected}</h2><IconButton label={t('关闭')} icon={<X />} onClick={clear} /></header>
      <p>{t('关联 {n} 项', { n: stats.get(selected)?.neighbours || 0 })}</p>
      <dl>{related.map((r, index) => {
        const other = r.source === selected ? r.target : r.source;
        return <div key={index}><dt title={r.source + ' ' + r.relationship + ' ' + r.target}>{r.relationship}</dt>
          <dd><Button type="link" size="small" onClick={() => setSelected(other)}>{other}</Button></dd></div>;
      })}</dl>
    </aside>}
  </div>;
}

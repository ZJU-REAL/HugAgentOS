import { useCallback, useDeferredValue, useEffect, useMemo, useState } from 'react';
import { Button, Dropdown, Input } from 'antd';
import { ChevronDown, ChevronRight, ListFilter, Search } from 'lucide-react';
import { t, tCtx } from '../../i18n';
import { Blank, IconButton, List, ListSkeleton, Row } from '../ui';
import { AuthGuide } from './ApiAuthGuide';
import { ApiDocDetail } from './ApiDocDetail';
import { normalizeOpenApi, type Endpoint, type HttpMethod, type OpenApiSchema } from './apiDocModel';
import { METHOD_OPTIONS } from '../../constants/routes';

interface ApiDocPanelProps {
  /** 顶栏的刷新按钮通过它重新读取接口定义 */
  onReloadRef?: { current: (() => void) | null };
}

async function loadSchema(): Promise<OpenApiSchema> {
  let reason = '';
  // 经 nginx 走 /api/openapi.json，本地直连后端走 /openapi.json
  for (const url of ['/api/openapi.json', '/openapi.json']) {
    try {
      const response = await fetch(url);
      if (response.ok) return await response.json();
      reason = `${url}: HTTP ${response.status}`;
    } catch (error) { reason = `${url}: ${error instanceof Error ? error.message : String(error)}`; }
  }
  throw new Error(reason);
}

/** 搜索时最多自动展开这么多个匹配的接口 */
const AUTO_OPEN_MAX = 60;

/** 左边找接口，右边看怎么调。 */
export function ApiDocPanel({ onReloadRef }: ApiDocPanelProps) {
  const [spec, setSpec] = useState<OpenApiSchema | null>(null);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [method, setMethod] = useState<HttpMethod | 'all'>('all');
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const [currentId, setCurrentId] = useState('');
  const read = useCallback(() => {
    loadSchema().then(setSpec, reason => setError(reason instanceof Error ? reason.message : String(reason)));
  }, []);
  const load = useCallback(() => { setError(''); read(); }, [read]);
  useEffect(() => {
    read();
    if (onReloadRef) onReloadRef.current = load;
    return () => { if (onReloadRef) onReloadRef.current = null; };
  }, [read, load, onReloadRef]);

  const endpoints = useMemo(() => spec ? normalizeOpenApi(spec) : [], [spec]);
  // 输入时先让输入框响应，筛选结果稍后跟上
  const keyword = useDeferredValue(query).trim().toLowerCase();
  const filtered = !!keyword || method !== 'all';
  const groups = useMemo(() => {
    const result = new Map<string, Endpoint[]>();
    for (const endpoint of endpoints) {
      if (method !== 'all' && endpoint.method !== method) continue;
      if (keyword && !`${endpoint.path} ${endpoint.summary} ${endpoint.description} ${endpoint.operationId || ''}`.toLowerCase().includes(keyword)) continue;
      result.set(endpoint.group, [...(result.get(endpoint.group) ?? []), endpoint]);
    }
    return [...result];
  }, [endpoints, keyword, method]);
  const current = endpoints.find(endpoint => endpoint.id === currentId);
  // 搜索结果不多时全部展开；一两个字母就匹配上几百个接口时只列分组，点开再看
  const matched = groups.reduce((sum, [, items]) => sum + items.length, 0);
  const autoOpen = filtered && matched <= AUTO_OPEN_MAX;
  const toggle = (group: string) => setOpened(value => { const next = new Set(value); if (!next.delete(group)) next.add(group); return next; });

  return <div className="jx-apiDocBody">
    <nav aria-label={t('接口')}>
      <Input prefix={<Search />} value={query} placeholder={t('搜索 {n} 个接口', { n: endpoints.length })} aria-label={t('搜索接口')} onChange={event => setQuery(event.target.value)}
        suffix={<Dropdown trigger={['click']} placement="bottomRight" menu={{ selectable: true, selectedKeys: [method], onClick: ({ key }) => setMethod(key as HttpMethod | 'all'),
          items: [{ key: 'all', label: t('全部方法') }, ...METHOD_OPTIONS.map(key => ({ key, label: key }))] }}>
          <IconButton label={t('按方法筛选')} icon={<ListFilter />} active={method !== 'all'} /></Dropdown>} />
      {!filtered && <List><Row title={t('快速开始')} selected={!current} onClick={() => setCurrentId('')} /></List>}
      {groups.map(([group, items]) => {
        const open = autoOpen || opened.has(group);
        return <List key={group}>
          <Row title={tCtx('apiGroup', group)} end={open ? <ChevronDown /> : <ChevronRight />} onClick={() => toggle(group)} />
          {open && items.map(endpoint => <Row key={endpoint.id} className="jx-apiDocItem" selected={endpoint.id === currentId} icon={<small>{endpoint.method === 'DELETE' ? 'DEL' : endpoint.method}</small>}
            title={<span title={endpoint.path}>{endpoint.summary || endpoint.path}</span>} onClick={() => setCurrentId(endpoint.id)} />)}
        </List>;
      })}
    </nav>
    {error && !spec ? <main><section><Blank inline error title={t('接口文档加载失败：{reason}', { reason: error })} onRetry={load} /></section></main>
      : !spec ? <main aria-busy="true"><section><ListSkeleton /></section></main>
      : filtered && !groups.length ? <main><section><Blank inline title={t('没有匹配的接口')} action={<Button size="small" onClick={() => { setQuery(''); setMethod('all'); }}>{t('清除筛选')}</Button>} /></section></main>
      : current ? <ApiDocDetail key={current.id} endpoint={current} components={spec.components || {}} /> : <AuthGuide />}
  </div>;
}

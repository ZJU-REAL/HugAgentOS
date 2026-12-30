import { useCallback, useDeferredValue, useEffect, useMemo, useState } from 'react';
import { Button, Dropdown, Input, Segmented } from 'antd';
import { ChevronDown, ChevronRight, ListFilter, Search } from 'lucide-react';
import { t, tCtx } from '../../i18n';
import { Blank, IconButton, List, ListSkeleton, Row } from '../ui';
import { projectApiExample } from '../../utils/projectApiExamples';
import { ApiCode } from './ApiCode';
import { ApiDocDetail } from './ApiDocDetail';
import { normalizeOpenApi, type Endpoint, type HttpMethod, type OpenApiSchema } from './apiDocModel';
import { METHOD_OPTIONS } from '../../constants/routes';
import { useAuthStore } from '../../stores/authStore';

interface ApiDocPanelProps {
  /** 顶栏的刷新按钮通过它重新读取接口定义 */
  onReloadRef?: { current: (() => void) | null };
}

/** 接口定义只对登录用户开放；带上服务端给的登录地址，登录后回到本页。 */
class SignInRequired extends Error {
  readonly loginUrl: string;
  constructor(loginUrl: string) { super('HTTP 401'); this.loginUrl = loginUrl; }
}

async function loadSchema(): Promise<OpenApiSchema> {
  let reason = '';
  // 经 nginx 走 /api/openapi.json，本地直连后端走 /openapi.json
  for (const url of ['/api/openapi.json', '/openapi.json']) {
    try {
      const response = await fetch(url);
      if (response.ok) return await response.json();
      if (response.status === 401) {
        const body = await response.json().catch(() => null);
        throw new SignInRequired(body?.data?.login_url || body?.detail?.data?.login_url || '');
      }
      reason = `${url}: HTTP ${response.status}`;
    } catch (error) {
      if (error instanceof SignInRequired) throw error;
      reason = `${url}: ${error instanceof Error ? error.message : String(error)}`;
    }
  }
  throw new Error(reason);
}

/** 搜索时最多自动展开这么多个匹配的接口 */
const AUTO_OPEN_MAX = 60;

/** 左边找接口，右边看怎么调。 */
export function ApiDocPanel({ onReloadRef }: ApiDocPanelProps) {
  const [spec, setSpec] = useState<OpenApiSchema | null>(null);
  const [error, setError] = useState('');
  const [loginUrl, setLoginUrl] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [method, setMethod] = useState<HttpMethod | 'all'>('all');
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const [currentId, setCurrentId] = useState('');
  const read = useCallback(() => {
    loadSchema().then(setSpec, reason => {
      if (reason instanceof SignInRequired) { setSpec(null); setLoginUrl(reason.loginUrl); }
      else setError(reason instanceof Error ? reason.message : String(reason));
    });
  }, []);
  const load = useCallback(() => { setError(''); setLoginUrl(null); read(); }, [read]);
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
    {loginUrl !== null ? <main><section><Blank inline title={t('未登录')} action={<Button size="small" type="primary" onClick={() => useAuthStore.getState().triggerExpired(loginUrl)}>{t('登录')}</Button>} /></section></main>
      : error && !spec ? <main><section><Blank inline error title={t('接口文档加载失败：{reason}', { reason: error })} onRetry={load} /></section></main>
      : !spec ? <main aria-busy="true"><section><ListSkeleton /></section></main>
      : filtered && !groups.length ? <main><section><Blank inline title={t('没有匹配的接口')} action={<Button size="small" onClick={() => { setQuery(''); setMethod('all'); }}>{t('清除筛选')}</Button>} /></section></main>
      : current ? <ApiDocDetail key={current.id} endpoint={current} components={spec.components || {}} /> : <AuthGuide />}
  </div>;
}

type Way = 'key' | 'cookie' | 'project' | 'agent';

/** 快速开始：接口定义里没有鉴权、401 和返回格式的说明，写在这里。 */
function AuthGuide() {
  const [way, setWay] = useState<Way>('key');
  const [streaming, setStreaming] = useState(true);
  const base = `${window.location.origin}/api/v1`;
  const call = `${base}/agents/responses`;
  const curl = way === 'project' ? projectApiExample(call, '<PROJECT_ID>', streaming) : [
    `curl${streaming ? ' -N' : ''} -X POST '${call}'`,
    way === 'cookie' ? "  -H 'Cookie: jx_session=<SESSION>'" : "  -H 'Authorization: Bearer sk-jx-<YOUR_API_KEY>'",
    "  -H 'Content-Type: application/json'",
    `  -d '{"chat_id": "demo", "message": "${t('你好')}", "stream": ${streaming}}'`,
  ].join(' \\\n');
  const notes: Record<Way, string> = {
    key: t('密钥以你的身份调用，拥有与你相同的权限。'),
    cookie: t('登录后由浏览器自动携带，无需手动设置。'),
    project: t('在项目页右上角创建项目密钥。'),
    agent: t('在智能体详情中创建，仅可访问该智能体。'),
  };
  return <main>
    <section className="jx-apiGuide">
      <h1>{t('快速开始')}</h1>
      <ol>
        <li><h2>{t('创建 API-Key')}</h2>
          <p><Button type="primary" onClick={() => window.open('/settings/apikey', '_blank')}>{t('创建')}</Button><span>{t('如无此入口，请联系管理员开通 API-Key 权限')}</span></p></li>
        <li><h2>{t('选择调用方式')}</h2>
          <Segmented value={way} onChange={setWay} options={[{ value: 'key', label: 'API-Key' }, { value: 'cookie', label: t('会话 Cookie') }, { value: 'project', label: t('项目密钥') }, { value: 'agent', label: t('智能体密钥') }]} />
          <dl><dt>{t('地址')}</dt><dd>{base}</dd><dt>{t('鉴权')}</dt><dd>{way === 'cookie' ? 'Cookie: jx_session' : 'Authorization: Bearer sk-jx-…'}</dd></dl>
          <p>{notes[way]}</p></li>
        <li><h2>{t('运行示例')}</h2><p>{t('返回回答即表示调用成功')}</p>
          <h2>{t('返回 401')}</h2><p>{t('未携带密钥，或密钥无效、已停用、已过期')}</p></li>
      </ol>
    </section>
    <aside>
      <ApiCode title="cURL">{curl}</ApiCode>
      <ApiCode title={t('返回')} tools={<Segmented size="small" value={streaming} onChange={setStreaming} options={[{ value: true, label: t('流式') }, { value: false, label: t('一次返回') }]} />}>
        {streaming ? 'data: {"type": "text", "delta": "…"}\ndata: [DONE]' : '{\n  "response": "…"\n}'}</ApiCode>
      <ApiCode title={t('管理接口响应格式')}>{'{\n  "code": 10000,\n  "message": "Success",\n  "data": {},\n  "trace_id": "…",\n  "timestamp": 0\n}'}</ApiCode>
    </aside>
  </main>;
}

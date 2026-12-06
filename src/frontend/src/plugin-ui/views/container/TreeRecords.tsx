import { Button, Pagination } from 'antd';
import { ExternalLink } from 'lucide-react';

import { ViewerLoading, ViewerMessage } from '../../../components/file/viewer';
import { t } from '../../../i18n';
import { fillTemplate, resolveText } from '../../i18n';
import { readArray, readNumber, readRecords, readText } from '../../pointer';
import type { ViewContext } from '../../ViewProps';
import type { ViewAction } from '../../types';
import type { TreeNode } from './treeData';

/** Records of one leaf: a table whose columns and wording come from the drill action. */
export function TreeRecords({ node, action, ctx }: { node: TreeNode; action: ViewAction; ctx: ViewContext }) {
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

import { useEffect, useMemo, useState } from 'react';
import { Button } from 'antd';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { getWikiIndexOverview, getWikiPage, getWikiPages, getWikiSourceChunks } from '../../api';
import { t } from '../../i18n';
import type { WikiIndexOverview, WikiPageBrief, WikiPageDetail, WikiSourceChunk } from '../../types';
import { mdToHtml } from '../../utils/markdown';
import { Blank, List, ListSkeleton, Row, Section } from '../ui';
import { wikiTypeLabel } from './kbModel';

/** 把正文里的 [[slug|显示名]] 换成可点击的链接，其余交给通用 markdown 渲染 */
function renderWiki(content: string): string {
  return mdToHtml(content.replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_match, slug: string, label?: string) =>
    `<a class="jx-wikiLink" data-wiki-slug="${slug.trim().replace(/"/g, '&quot;')}" href="#">${(label || slug).trim()}</a>`));
}

/** 全部：按类型列出代表页面。 */
export function WikiOverview({ kbId, onOpen }: { kbId: string; onOpen: (slug: string) => void }) {
  const [data, setData] = useState<WikiIndexOverview | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useResetOnChange([kbId, attempt], () => setError(false));
  useEffect(() => {
    let active = true;
    getWikiIndexOverview(kbId, 12).then(value => { if (active) setData(value); }, () => { if (active) setError(true); });
    return () => { active = false; };
  }, [kbId, attempt]);
  if (error) return <Blank inline error title={t('Wiki 加载失败')} onRetry={() => setAttempt(value => value + 1)} />;
  if (!data) return <ListSkeleton />;
  const groups = data.groups.filter(group => group.total > 0);
  return <>
    {data.intro && <div className="jx-md jx-wikiIntro" dangerouslySetInnerHTML={{ __html: mdToHtml(data.intro) }} />}
    {!groups.length && <Blank inline title={t('暂无 Wiki 页面')} />}
    {groups.map(group => <Section key={group.type} title={`${wikiTypeLabel(group.type, group.type_label)} ${group.total.toLocaleString()}`}>
      <List cols className="jx-kbDocs">{group.items.map(item => <Row key={item.slug} title={item.title} detail={item.summary} onClick={() => onOpen(item.slug)} />)}</List>
    </Section>)}
  </>;
}

/** 文档摘要：一份文档一页。 */
export function WikiSummaries({ kbId, onOpen }: { kbId: string; onOpen: (slug: string) => void }) {
  const [pages, setPages] = useState<WikiPageBrief[] | null>(null);
  const [count, setCount] = useState(80);
  const [total, setTotal] = useState(0);
  useEffect(() => {
    let active = true;
    getWikiPages(kbId, { pageType: 'summary', pageSize: count }).then(value => { if (active) { setPages(value.pages); setTotal(value.total); } }, () => { if (active) setPages([]); });
    return () => { active = false; };
  }, [kbId, count]);
  if (!pages) return <ListSkeleton />;
  if (!pages.length) return <Blank inline title={t('暂无文档摘要')} />;
  return <>
    <List cols className="jx-kbDocs">{pages.map(page => <Row key={page.slug} title={page.title} detail={page.summary} onClick={() => onOpen(page.slug)} />)}</List>
    {total > pages.length && pages.length >= count && <Button type="text" className="jx-spaceMore" onClick={() => setCount(count + 80)}>{t('更多')}</Button>}
  </>;
}

/** 一页 Wiki，右边是它依据的原文。 */
export function WikiArticle({ kbId, slug, onOpen }: { kbId: string; slug: string; onOpen: (slug: string) => void }) {
  const [page, setPage] = useState<WikiPageDetail | null>(null);
  const [sources, setSources] = useState<WikiSourceChunk[]>([]);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useResetOnChange([kbId, slug, attempt], () => { setPage(null); setSources([]); setError(false); });
  useEffect(() => {
    let active = true;
    getWikiPage(kbId, slug).then(value => {
      if (!active) return;
      setPage(value);
      if (value.source_refs?.length) void getWikiSourceChunks(kbId, slug, 6).then(result => { if (active) setSources(result.chunks); }, () => undefined);
    }, () => { if (active) setError(true); });
    return () => { active = false; };
  }, [kbId, slug, attempt]);
  const html = useMemo(() => page ? renderWiki(page.content) : '', [page]);
  if (error) return <Blank inline error title={t('页面加载失败')} onRetry={() => setAttempt(value => value + 1)} />;
  if (!page) return <ListSkeleton />;
  return <div className="jx-wikiArticle">
    <article>
      <h1>{page.title}{!!page.aliases?.length && <small>{t('别名：{names}', { names: page.aliases.join('、') })}</small>}</h1>
      <div className="jx-md" dangerouslySetInnerHTML={{ __html: html }} onClick={event => {
        const link = (event.target as HTMLElement).closest<HTMLElement>('[data-wiki-slug]');
        if (!link) return;
        event.preventDefault();
        onOpen(link.dataset.wikiSlug!);
      }} />
      {!!page.related_pages?.length && <footer><h2>{t('相关')}</h2>
        <div>{page.related_pages.slice(0, 24).map(related => <Button key={related.slug} type="link" size="small" onClick={() => onOpen(related.slug)}>{related.title}</Button>)}</div></footer>}
    </article>
    {sources.length > 0 && <aside><h2>{t('原文')}</h2>{sources.map(source => <section key={source.chunk_id}><h3>{source.document_title || t('原始文档')}</h3><p>{source.content}</p></section>)}</aside>}
  </div>;
}

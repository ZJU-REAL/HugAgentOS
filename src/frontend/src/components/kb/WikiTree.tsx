import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { getWikiFolders, getWikiPages } from '../../api';
import { t } from '../../i18n';
import type { WikiFolder, WikiPageBrief } from '../../types';
import { List, ListSkeleton, Row } from '../ui';

interface FolderContent { folders: WikiFolder[]; pages: WikiPageBrief[]; total: number }

interface WikiTreeProps {
  kbId: string;
  /** 逗号分隔的页面类型，决定这棵树统计与展示哪些页 */
  pageTypes: string;
  activeSlug: string | null;
  onSelectPage: (slug: string) => void;
}

/** Wiki 目录：展开才加载下一层。换库由调用方通过 key 重挂载。 */
export function WikiTree({ kbId, pageTypes, activeSlug, onSelectPage }: WikiTreeProps) {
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

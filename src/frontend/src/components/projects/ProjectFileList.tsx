import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Tree } from 'antd';
import { ChevronRight, Eye, LoaderCircle, Trash2 } from 'lucide-react';
import type { DataNode } from 'antd/es/tree';
import { listProjectFilePage, type ProjectFileFolder, type ProjectFilePage } from '../../api/projects';
import type { ProjectFileItem } from '../../types';
import { t } from '../../i18n';
import { formatDayLabel } from '../../utils/listTime';
import { FileGlyph, IconButton } from '../ui';
import { fmtBytes, leafName } from './projectFileDisplay';

interface FileNode extends DataNode {
  file?: ProjectFileItem;
  folderPath?: string;
  fileCount?: number;
  /** A "load the next page of this listing" row. */
  more?: string;
  children?: FileNode[];
}
/** What has been loaded of one folder (or, while searching, of the matches). `next` is null once complete. */
interface Listing { items: ProjectFileItem[]; folders: ProjectFileFolder[]; next: number | null; error?: string }
interface Props {
  projectId: string;
  /** The root folder's first page, loaded with the project. */
  root: ProjectFilePage;
  /** Search the whole project instead of browsing folder by folder. */
  query: string;
  canEdit: boolean;
  expandedKeys: React.Key[];
  onExpandedKeysChange: (keys: React.Key[]) => void;
  onPreview: (file: ProjectFileItem) => void;
  onDelete: (file: ProjectFileItem) => void;
  onDeleteFolder: (name: string) => void;
}

const viewportHeight = () => Math.max(240, window.innerHeight - 120);
const fromPage = (page: ProjectFilePage): Listing => ({ items: page.items, folders: page.folders, next: page.next_offset });

const fileNode = (file: ProjectFileItem): FileNode => ({ key: 'file:' + file.id, title: leafName(file), file, isLeaf: true });
const moreNode = (listing: string, offset: number): FileNode => ({ key: `more:${listing}:${offset}`, more: listing, isLeaf: true });

/** Search results arrive as a flat list: group what has loaded by folder, as the old full tree did. */
function searchTree(items: ProjectFileItem[]): FileNode[] {
  const folders = new Map<string, FileNode>();
  const roots: FileNode[] = [];
  for (const file of items) {
    let siblings = roots;
    let path = '';
    for (const part of (file.folder_path || '').split('/').filter(Boolean)) {
      path = path ? `${path}/${part}` : part;
      let folder = folders.get(path);
      if (!folder) {
        folder = { key: 'folder:' + path, title: part, folderPath: path, fileCount: 0, children: [] };
        folders.set(path, folder);
        siblings.push(folder);
      }
      folder.fileCount! += 1;
      siblings = folder.children!;
    }
    siblings.push(fileNode(file));
  }
  for (const nodes of [roots, ...Array.from(folders.values(), folder => folder.children!)]) {
    nodes.sort((a, b) => Number(!!a.file) - Number(!!b.file));
  }
  return roots;
}

/** Loads the next page when it scrolls into view: the virtual tree mounts only rows on screen. */
function LoadMoreRow({ listing, error, load }: { listing: string; error?: string; load: (listing: string) => void }) {
  useEffect(() => { if (!error) load(listing); }, [error, listing, load]);
  if (error) return <span className="jx-projectFiles-row jx-projectFiles-more" role="alert">
    <span className="jx-projectFiles-name" title={error}>{t('加载失败')}</span>
    <Button type="link" size="small" onClick={event => { event.stopPropagation(); load(listing); }}>{t('重试')}</Button>
  </span>;
  return <span className="jx-projectFiles-row jx-projectFiles-more" role="status">
    <LoaderCircle className="jx-spin" aria-hidden="true" /><span className="jx-projectFiles-name">{t('加载中…')}</span>
  </span>;
}

/**
 * Project files, loaded as they are needed: the root folder comes with the project, a folder's
 * contents when it is opened, and each listing a page at a time as it scrolls into view.
 * Only rows on screen are mounted, even when one folder has thousands of files.
 */
export default memo(function ProjectFileList({ projectId, root, query, canEdit, expandedKeys, onExpandedKeysChange, onPreview, onDelete, onDeleteFolder }: Props) {
  // The parent remounts this list when the root or the query changes, so state starts fresh.
  const [listings, setListings] = useState<Record<string, Listing>>(() => (query ? {} : { '': fromPage(root) }) as Record<string, Listing>);
  // Written only outside render, before each state update, so a row that mounts right
  // after a page lands already sees where the next page starts.
  const listingsRef = useRef(listings);
  const commit = useCallback((update: (previous: Record<string, Listing>) => Record<string, Listing>) => {
    listingsRef.current = update(listingsRef.current);
    setListings(listingsRef.current);
  }, []);
  const inflight = useRef(new Set<string>());
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const load = useCallback((folder: string) => {
    const current = listingsRef.current[folder];
    if (inflight.current.has(folder) || current?.next === null) return;
    const offset = current?.next ?? 0;
    inflight.current.add(folder);
    if (current?.error) commit(previous => ({ ...previous, [folder]: { ...previous[folder], error: undefined } }));
    listProjectFilePage(projectId, query ? { q: query, offset } : { folder, offset })
      .then(page => {
        if (!alive.current) return;
        commit(previous => {
          const before = previous[folder];
          return { ...previous, [folder]: {
            items: [...(before?.items || []), ...page.items],
            folders: offset === 0 ? page.folders : before?.folders || [],
            next: page.next_offset,
          } };
        });
      })
      .catch(failure => {
        if (!alive.current) return;
        const error = (failure as Error)?.message || t('加载失败');
        commit(previous => ({ ...previous, [folder]: { ...(previous[folder] || { items: [], folders: [], next: offset }), error } }));
      })
      .finally(() => inflight.current.delete(folder));
  }, [commit, projectId, query]);

  const treeData = useMemo(() => {
    if (query) {
      const listing = listings[''];
      if (!listing) return [moreNode('', 0)];
      const nodes = searchTree(listing.items);
      return listing.next === null ? nodes : [...nodes, moreNode('', listing.next)];
    }
    const build = (folder: string): FileNode[] => {
      const listing = listings[folder];
      // Not opened yet: its one child loads the folder when the folder is expanded.
      if (!listing) return [moreNode(folder, 0)];
      const nodes: FileNode[] = [
        ...listing.folders.map(child => ({ key: 'folder:' + child.path, title: child.name, folderPath: child.path,
          fileCount: child.file_count, children: expandedKeys.includes('folder:' + child.path) ? build(child.path) : [moreNode(child.path, 0)] })),
        ...listing.items.map(fileNode),
      ];
      return listing.next === null ? nodes : [...nodes, moreNode(folder, listing.next)];
    };
    return build('');
  }, [listings, query, expandedKeys]);

  // While searching, a folder opens when its first match arrives; the user may close it again.
  const opened = useRef(new Set<React.Key>());
  useEffect(() => {
    if (!query) return;
    const fresh: React.Key[] = [];
    const visit = (nodes: FileNode[]) => nodes.forEach(node => {
      if (node.folderPath === undefined) return;
      if (!opened.current.has(node.key)) { opened.current.add(node.key); fresh.push(node.key); }
      visit(node.children!);
    });
    visit(treeData);
    if (fresh.length) onExpandedKeysChange([...expandedKeys, ...fresh]);
  }, [query, treeData, expandedKeys, onExpandedKeysChange]);

  // 列表占满资料栏；虚拟滚动需要一个确定的高度。
  const [height, setHeight] = useState(viewportHeight);
  useEffect(() => {
    const update = () => setHeight(viewportHeight());
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);

  return <Tree<FileNode> className="jx-projectFiles-tree" treeData={treeData} height={height} itemHeight={36} switcherIcon={null}
    virtual blockNode selectable={false} expandedKeys={expandedKeys} onExpand={keys => onExpandedKeysChange(keys)}
    onClick={(_, node) => {
      if (node.file || node.more !== undefined) return;
      onExpandedKeysChange(expandedKeys.includes(node.key) ? expandedKeys.filter(key => key !== node.key) : [...expandedKeys, node.key]);
    }}
    titleRender={node => {
      if (node.more !== undefined) return <LoadMoreRow listing={node.more} error={listings[node.more]?.error} load={load} />;
      const file = node.file;
      // 行内按钮自己接管焦点和键盘：事件冒到 Tree 会激活第一行，把目标滚走。
      const guard = { onFocus: (event: React.FocusEvent) => event.stopPropagation(), onKeyDown: (event: React.KeyboardEvent) => event.stopPropagation() };
      if (!file) return <span className="jx-projectFiles-row jx-revealHost is-folder" {...guard}>
        <ChevronRight aria-hidden="true" className={expandedKeys.includes(node.key) ? 'is-open' : ''} />
        <span className="jx-projectFiles-name" title={String(node.title)}>{node.title as string}</span>
        <span className="jx-projectFiles-meta">{t('{n} 个', { n: node.fileCount! })}</span>
        {canEdit && <span className="jx-projectFiles-actions jx-revealSwap">{/* layout-ok: one icon button */}
          <IconButton label={t('删除文件夹')} icon={<Trash2 />} onClick={event => { event.stopPropagation(); onDeleteFolder(node.folderPath!); }} />
        </span>}
      </span>;
      return <span className="jx-projectFiles-row jx-revealHost" {...guard}>
        <button type="button" className="jx-projectFiles-open" onClick={() => onPreview(file)} title={file.name}>
          <FileGlyph name={file.name} /><span className="jx-projectFiles-name">{leafName(file)}</span>
        </button>
        <span className="jx-projectFiles-meta"><time className="jx-revealHide">{formatDayLabel(file.created_at)}</time><span className="jx-revealSwap">{fmtBytes(file.size_bytes || 0)}</span></span>
        <span className="jx-projectFiles-actions jx-revealSwap">{/* layout-ok: two icon buttons */}
          <IconButton label={t('预览')} icon={<Eye />} onClick={() => onPreview(file)} />
          {canEdit && <IconButton label={t('删除')} icon={<Trash2 />} onClick={() => onDelete(file)} />}
        </span>
      </span>;
    }} />;
});

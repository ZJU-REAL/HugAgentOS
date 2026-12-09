import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Input, Modal, Segmented, message } from 'antd';
import { ChevronDown, ChevronRight, Folder, FolderOpen, HardDrive, Search, Users } from 'lucide-react';
import { useComposerDraft } from '../../stores/composerStore';
import { useDelayedFlag } from '../../hooks';
import { t } from '../../i18n';
import type { ResourceItem } from '../../types';
import { formatListTime } from '../../utils/listTime';
import { Blank, FileGlyph, List, ListSkeleton, Row } from '../ui';
import { FilePreviewPane } from './FilePreviewPane';
import {
  listSpaceRoots, listSpaceEntries, referenceSpaceFile, spaceQuery,
  type SpaceEntry, type SpaceRoot,
} from '../myspace/spaceFilesApi';
import './MySpaceImportModal.css';

const IMAGE_NAME = /\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i;

interface Props {
  draftKey?: string;
  open: boolean;
  onClose: () => void;
  title?: string;
}

type Tab = 'all' | 'document' | 'image';
/** 目录树节点 key：空间 id 与目录路径拼在一起，空路径即空间根。 */
const scopeKey = (space: string, path: string) => `${space}|${path}`;
function parseScopeKey(key: string) {
  const split = key.indexOf('|');
  return { space: key.slice(0, split), path: key.slice(split + 1) };
}
/** 目录树只需要前几页的子目录，避免超大目录一次翻几十页。 */
const TREE_PAGE_LIMIT = 5;

function toItem(space: string, entry: SpaceEntry): ResourceItem {
  return {
    id: scopeKey(space, entry.path), file_id: space + ':' + entry.path, name: entry.name,
    type: IMAGE_NAME.test(entry.name) ? 'image' : 'document', size: entry.size,
    created_at: entry.modified_at || '', origin: 'cloud',
    download_url: '/v1/myspace/content?' + spaceQuery(space, entry.path),
  };
}

export function MySpaceImportModal({ draftKey, open, onClose, title }: Props) {
  const [roots, setRoots] = useState<SpaceRoot[]>([]);
  /** 已加载的子目录，key 为父节点 scopeKey。 */
  const [dirs, setDirs] = useState<Record<string, SpaceEntry[]>>({});
  const [scope, setScope] = useState({ space: '', path: '' });
  const [keyword, setKeyword] = useState('');
  /** 搜索交给后端，输入停顿后再发请求，避免每敲一个字打一次接口。 */
  const [debouncedKeyword, setDebouncedKeyword] = useState('');
  const [activeTab, setActiveTab] = useState<Tab>('all');
  /** Folders matching the search; browsing folders happens in the list of sources. */
  const [folders, setFolders] = useState<SpaceEntry[]>([]);
  const [items, setItems] = useState<ResourceItem[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState<Map<string, ResourceItem>>(new Map());
  const [previewItem, setPreviewItem] = useState<ResourceItem | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const generation = useRef(0);
  const { addImportedSpaceFiles } = useComposerDraft(draftKey);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedKeyword(keyword.trim()), 300);
    return () => clearTimeout(timer);
  }, [keyword]);

  const loadDirs = useCallback(async (space: string, path: string) => {
    const found: SpaceEntry[] = [];
    let next: string | undefined;
    for (let page = 0; page < TREE_PAGE_LIMIT; page++) {
      const result = await listSpaceEntries(space, path, next);
      found.push(...result.entries.filter(entry => entry.is_directory));
      next = result.next_cursor || undefined;
      if (!next) break;
    }
    setDirs(previous => ({ ...previous, [scopeKey(space, path)]: found }));
  }, []);

  // 打开时重置状态，加载空间列表和各空间的一级目录
  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    setSelected(new Map()); setKeyword(''); setDebouncedKeyword('');
    setActiveTab('all'); setPreviewItem(null); setDirs({}); setError('');
    void listSpaceRoots(abort.signal).then(result => {
      setRoots(result.items);
      setScope({ space: result.items[0]?.space_id || '', path: '' });
      result.items.forEach(root => void loadDirs(root.space_id, '').catch(() => undefined));
    }).catch(reason => { if (!abort.signal.aborted) setError(String(reason)); });
    return () => abort.abort();
  }, [open, loadDirs]);

  const fetchPage = useCallback(async (next: string | undefined, token: number) => {
    if (next) setLoadingMore(true); else setLoading(true);
    setError('');
    try {
      const page = await listSpaceEntries(scope.space, scope.path, next, undefined, debouncedKeyword || undefined);
      if (generation.current !== token) return;
      const files = page.entries.filter(entry => !entry.is_directory).map(entry => toItem(scope.space, entry));
      setItems(previous => next ? [...previous, ...files] : files);
      if (debouncedKeyword) setFolders(previous => [...(next ? previous : []), ...page.entries.filter(entry => entry.is_directory)]);
      setCursor(page.next_cursor);
    } catch (reason) {
      if (generation.current === token) setError(reason instanceof Error ? reason.message : t('文件列表加载失败'));
    } finally {
      if (generation.current === token) { setLoading(false); setLoadingMore(false); }
    }
  }, [scope, debouncedKeyword]);

  useEffect(() => {
    const token = ++generation.current;
    if (!open || !scope.space) return;
    setItems([]); setFolders([]); setCursor(null);
    void fetchPage(undefined, token);
  }, [open, scope, debouncedKeyword, attempt, fetchPage]);

  const loadMore = () => {
    if (loading || loadingMore || !cursor || error) return;
    void fetchPage(cursor, generation.current);
  };

  const openFolder = (space: string, path: string) => {
    setScope({ space, path });
    setKeyword(''); setDebouncedKeyword(''); setPreviewItem(null);
    if (!dirs[scopeKey(space, path)]) void loadDirs(space, path).catch(() => undefined);
  };

  const toggleItem = (id: string) => {
    setSelected(previous => {
      const next = new Map(previous);
      const item = items.find(candidate => candidate.id === id);
      if (next.has(id)) next.delete(id);
      else if (item) next.set(id, item);
      return next;
    });
  };

  const handleConfirm = async () => {
    setSubmitting(true);
    try {
      const files = [];
      for (const id of selected.keys()) {
        const { space, path } = parseScopeKey(id);
        files.push(await referenceSpaceFile(space, path));
      }
      if (files.length) addImportedSpaceFiles(files);
      onClose();
    } catch (reason) { void message.error(reason instanceof Error ? reason.message : String(reason)); }
    finally { setSubmitting(false); }
  };

  /** A folder, then its subfolders while it is open. */
  const source = (space: string, path: string, name: string, depth: number, kind?: SpaceRoot['kind']) => {
    const key = scopeKey(space, path);
    const current = scope.space === space && scope.path === path;
    const open = depth === 0 || (scope.space === space && (scope.path === path || scope.path.startsWith(path + '/')));
    const children = dirs[key];
    // 子目录还没加载时也留出箭头位，加载后没有子目录才去掉，避免名称跳动
    const expandable = children === undefined || children.length > 0;
    const Chevron = open ? ChevronDown : ChevronRight;
    const Icon = depth === 0 ? (kind === 'team' ? Users : HardDrive) : open && children?.length ? FolderOpen : Folder;
    return <div key={key}>
      <button type="button" className="jx-spaceImport-source" title={name} aria-current={current || undefined} aria-expanded={expandable ? open : undefined}
        style={{ paddingLeft: 4 + depth * 16 }} onClick={() => openFolder(space, path)}>
        <span className="jx-spaceImport-chevron">{expandable && <Chevron aria-hidden="true" />}</span>
        <Icon className="jx-spaceImport-sourceIcon" aria-hidden="true" />
        <span className="jx-spaceImport-sourceName">{name}</span>
      </button>
      {open && children?.map(entry => source(space, entry.path, entry.name, depth + 1))}
    </div>;
  };

  const imageCount = items.filter(item => item.type === 'image').length;
  const more = cursor ? '+' : '';
  const visibleItems = activeTab === 'all' ? items : items.filter(item => item.type === activeTab);
  const showSkeleton = useDelayedFlag(loading);

  return <Modal open={open} onCancel={onClose} width="min(1240px, 94vw)" centered title={title || t('从我的空间导入')} className="jx-spaceImport" destroyOnHidden
    footer={<>
      <span className="jx-spaceImport-count">{selected.size > 0 && t('已选 {n} 个', { n: selected.size })}</span>
      <Button type="text" onClick={onClose} disabled={submitting}>{t('取消')}</Button>
      <Button type="primary" onClick={() => void handleConfirm()} disabled={selected.size === 0} loading={submitting}>{t('导入')}</Button>
    </>}>
    <div className="jx-spaceImport-head">
      <Input className="jx-pageSearch" placeholder={t('搜索文件')} aria-label={t('搜索文件')} prefix={<Search />} value={keyword} allowClear onChange={event => setKeyword(event.target.value)} />
      <Segmented value={activeTab} onChange={setActiveTab} options={[
        { value: 'all' as Tab, label: t('全部') },
        { value: 'document' as Tab, label: t('文档 {n}', { n: `${items.length - imageCount}${more}` }) },
        { value: 'image' as Tab, label: t('图片 {n}', { n: `${imageCount}${more}` }) },
      ]} />
    </div>
    <div className={`jx-spaceImport-body${previewItem ? ' has-preview' : ''}`}>
      <nav className="jx-spaceImport-sources" aria-label={t('选择来源')}>
        {roots.map(root => source(root.space_id, '', root.kind === 'personal' ? t('我的空间') : root.name, 0, root.kind))}
      </nav>
      <div className="jx-spaceImport-files" onScroll={event => {
        const element = event.currentTarget;
        if (element.scrollHeight - element.scrollTop - element.clientHeight < 100) loadMore();
      }}>
        {showSkeleton ? <ListSkeleton rows={8} /> : loading ? null
          : error && items.length === 0 ? <Blank error title={error} action={<Button size="small" onClick={() => setAttempt(value => value + 1)}>{t('重试')}</Button>} />
            : visibleItems.length + folders.length === 0 ? <Blank title={debouncedKeyword ? t('未找到“{name}”', { name: debouncedKeyword }) : t('暂无文件')} /> : <List>
              {folders.map(entry => <Row key={entry.path} icon={<Folder />} title={entry.name} onClick={() => openFolder(scope.space, entry.path)} />)}
              {visibleItems.map(item => <Row key={item.id} title={item.name} selected={previewItem?.id === item.id} end={formatListTime(item.created_at)}
                icon={<span className="jx-spaceImport-fileLead">
                  <Checkbox checked={selected.has(item.id)} aria-label={item.name} onChange={() => toggleItem(item.id)} onClick={event => event.stopPropagation()} />
                  <FileGlyph name={item.name} />
                </span>}
                onClick={() => setPreviewItem(item)} />)}
            </List>}
        {items.length > 0 && cursor && <Button type="text" size="small" loading={loadingMore} onClick={loadMore}>{t('加载更多')}</Button>}
      </div>
      {previewItem && <div className="jx-spaceImport-preview"><FilePreviewPane item={previewItem} /></div>}
    </div>
  </Modal>;
}

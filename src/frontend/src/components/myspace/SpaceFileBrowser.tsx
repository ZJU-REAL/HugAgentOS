import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Dropdown, message, type MenuProps } from 'antd';
import {
  ArrowLeft, ChevronsUpDown, FileUp, FolderInput, FolderOpen, FolderPlus, FolderUp, Image, ListChecks, LoaderCircle,
  MessageCircle, Plus, RefreshCw, TextCursorInput, Trash2, Users, X,
} from 'lucide-react';
import { t } from '../../i18n';
import { useDelayedFlag } from '../../hooks';
import { useFileDropZone } from '../../hooks/useFileDropZone';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { useCanvasStore } from '../../stores/canvasStore';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import type { StorageUsage } from '../../types';
import { formatStorageSize } from '../../utils/storageSize';
import { AskCard, Blank, confirmDanger, FileGlyph, FrameTop, IconButton, List, ListSkeleton, MoreMenu, Page, Row, SearchAction, Section } from '../ui';
import { useCatalogStore, useChatStore } from '../../stores';
import { chatDraftKey, readComposer } from '../../stores/composerStore';
import { referenceSpaceFile } from './spaceFilesApi';
import { SpaceFileRow, NameRow } from './SpaceFileRow';
import { SpaceImageGrid } from './SpaceImageGrid';
import { SpacePermissions } from './SpacePermissions';
import {
  createSpaceDirectory, deleteSpaceEntry, downloadSpaceFile, getMySpaceUsage, joinPath, moveSpaceEntry, parentPath, spaceQuery, type SpaceEntry,
} from './spaceFilesApi';
import { useSpaceCanvas } from './useSpaceCanvas';
import { useSpaceDirectory } from './useSpaceDirectory';
import { useSpaceUploads } from './useSpaceUploads';
import { MB } from '../../constants/units';

const isImage = (name: string) => /\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i.test(name);
const newest = (a: SpaceEntry, b: SpaceEntry) => (b.modified_at || '').localeCompare(a.modified_at || '');

export function SpaceFileBrowser({ kind }: { kind: 'personal' | 'team' }) {
  const [query, setQuery] = useState('');
  const { revision, roots, selected, open, path, setPath, page, loading, initializing, busy, error, root, writable, reload, perform, loadMore } = useSpaceDirectory(kind, query);
  const canEdit = !!writable && !busy;

  // Another view (the run monitor) asked for a folder: open it once its space is listed.
  const pendingFolder = useMySpaceStore(state => state.pendingFolder);
  useEffect(() => {
    if (!pendingFolder || !roots.some(item => item.space_id === pendingFolder.space)) return;
    open(pendingFolder.space, pendingFolder.path);
    useMySpaceStore.getState().clearPendingFolder();
  }, [pendingFolder, roots, open]);

  const [images, setImages] = useState(false);
  const [bySize, setBySize] = useState(false);
  const [editing, setEditing] = useState<'directory' | SpaceEntry | null>(null);
  const [picked, setPicked] = useState<ReadonlySet<string> | null>(null);
  const location = selected + ':' + path;
  useEffect(() => { setPicked(null); setEditing(null); }, [location]);

  // My Space limits set by the administrator; refreshed whenever the listing reloads.
  const [usage, setUsage] = useState<StorageUsage | null>(null);
  useEffect(() => {
    if (kind !== 'personal') return;
    const abort = new AbortController();
    getMySpaceUsage(abort.signal).then(setUsage, () => undefined);
    return () => abort.abort();
  }, [kind, revision]);
  const quota = usage?.quota_mb ? usage.quota_mb * MB : 0;
  const left = quota ? Math.max(quota - (usage?.used_bytes ?? 0), 0) : 0;

  const uploads = useSpaceUploads({ space: selected, path, usage: kind === 'personal' ? usage : null, onStored: reload });
  const { dragActive, dropZoneProps } = useFileDropZone(!!writable, files => void uploads.upload(Array.from(files)));
  const sending = uploads.items.filter(item => item.state !== 'failed');
  const isMobile = useIsMobileViewport();
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const pickFiles = () => fileInput.current?.click();

  // Fast listings skip the skeleton entirely; a shown skeleton stays long enough not to flicker.
  const pending = (loading || initializing) && !page;
  const showSkeleton = useDelayedFlag(pending);

  // Rows being deleted leave the list at once; a failed one comes back, and the next listing replaces the set.
  const [deleting, setDeleting] = useState<ReadonlySet<string>>(new Set());
  useEffect(() => setDeleting(new Set()), [page]);
  const entries = (page?.entries ?? []).filter(entry => !deleting.has(entry.path));
  const folders = entries.filter(entry => entry.is_directory);
  const files = entries.filter(entry => !entry.is_directory && (!images || isImage(entry.name)))
    .sort(bySize ? (a, b) => b.size - a.size : newest);
  const pickedEntries = entries.filter(entry => picked?.has(entry.path));
  const pickedFiles = pickedEntries.filter(entry => !entry.is_directory);

  const openFile = useSpaceCanvas();
  const openedPath = useCanvasStore(state => state.isOpen && state.artifact?.space?.id === selected ? state.artifact.space.path : null);
  const openEntry = (entry: SpaceEntry) => {
    if (entry.is_directory) { setPath(entry.path); return; }
    const id = selected + ':' + entry.path;
    openFile({ id, file_id: id, name: entry.name, type: isImage(entry.name) ? 'image' : 'document', size: entry.size,
      created_at: entry.modified_at || '', origin: 'cloud', download_url: '/v1/myspace/content?' + spaceQuery(selected, entry.path) });
  };
  const download = (entry: SpaceEntry) => void downloadSpaceFile(selected, entry).catch(reason => message.error(t('下载失败：{reason}', { reason: String(reason) })));
  const ask = (targets: SpaceEntry[]) => void askSpaceFiles(selected, targets.map(entry => entry.path))
    .catch(reason => message.error(reason instanceof Error ? reason.message : String(reason)));

  // One pass for any number of items: a single busy state and reload, then one message saying what happened.
  async function each(targets: SpaceEntry[], run: (entry: SpaceEntry) => Promise<unknown>) {
    const failed: SpaceEntry[] = [];
    let reason = '';
    await perform(async () => {
      for (const entry of targets) {
        try { await run(entry); } catch (cause) {
          failed.push(entry);
          reason ||= cause instanceof Error ? cause.message : String(cause);
        }
      }
    });
    return { failed, reason };
  }
  async function remove(targets: SpaceEntry[]) {
    setPicked(null);
    setDeleting(new Set(targets.map(entry => entry.path)));
    const { failed, reason } = await each(targets, entry => deleteSpaceEntry(selected, entry));
    if (failed.length) {
      setDeleting(new Set());
      void message.error({ duration: 6, content: t('{n} 项删除失败：{reason}', { n: failed.length, reason }) });
    } else void message.success(targets.length === 1 ? t('已删除「{name}」', { name: targets[0].name }) : t('已删除 {n} 项', { n: targets.length }));
  }
  const confirmRemove = (targets: SpaceEntry[]) => confirmDanger({
    title: targets.length === 1 ? t('删除“{name}”？', { name: targets[0].name }) : t('删除 {n} 项？', { n: targets.length }),
    content: targets.some(entry => entry.is_directory) ? t('文件夹内的文件将一并删除，此操作无法恢复。') : t('此操作无法恢复。'),
    onOk: () => { void remove(targets); },
  });
  async function move(targets: SpaceEntry[], folder: string) {
    setPicked(null);
    const { failed, reason } = await each(targets, entry => moveSpaceEntry(selected, entry.path, joinPath(folder, entry.name)));
    if (failed.length) void message.error({ duration: 6, content: t('{n} 项移动失败：{reason}', { n: failed.length, reason }) });
    else void message.success(t('已移动 {n} 项', { n: targets.length }));
  }
  /** 能移到的地方：上一级和这里的其他文件夹。 */
  const moveItems = (targets: SpaceEntry[]): MenuProps['items'] => [
    ...(path ? [{ key: '..', label: t('上级目录'), onClick: () => void move(targets, parentPath(path)) }] : []),
    ...folders.filter(folder => !targets.includes(folder)).map(folder => ({ key: folder.path, label: folder.name, onClick: () => void move(targets, folder.path) })),
  ];
  const entryMenu = (entry: SpaceEntry): MenuProps['items'] => {
    const places = moveItems([entry]);
    return [
      { key: 'open', icon: <FolderOpen />, label: t('打开'), onClick: () => openEntry(entry) },
      ...(entry.is_directory ? [] : [{ key: 'ask', icon: <MessageCircle />, label: t('基于文件提问'), onClick: () => ask([entry]) }]),
      ...(canEdit ? [
        { key: 'rename', icon: <TextCursorInput />, label: t('重命名'), onClick: () => setEditing(entry) },
        ...(places?.length ? [{ key: 'move', icon: <FolderInput />, label: t('移动到'), children: places }] : []),
        { type: 'divider' as const },
        { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmRemove([entry]) },
      ] : []),
      ...(entry.is_directory ? [] : [{ type: 'divider' as const }, { key: 'size', disabled: true, label: formatStorageSize(entry.size) }]),
    ];
  };

  const addItems: MenuProps['items'] = [
    { key: 'directory', icon: <FolderPlus />, label: t('新建文件夹'), disabled: !canEdit, onClick: () => { setImages(false); setEditing('directory'); } },
    { key: 'folder', icon: <FolderUp />, label: t('上传文件夹'), onClick: () => folderInput.current?.click() },
  ];
  const menu: MenuProps['items'] = [
    ...(writable && !isMobile ? addItems : []),
    ...(entries.length ? [{ key: 'pick', icon: <ListChecks />, label: t('多选'), onClick: () => { setImages(false); setPicked(new Set()); } }] : []),
    { key: 'refresh', icon: <RefreshCw />, label: t('刷新'), onClick: reload },
    ...(quota ? [{ type: 'divider' as const }, { key: 'usage', disabled: true,
      label: <span className="jx-spaceUsage"><span>{t('已用')}</span><span>{formatStorageSize(usage?.used_bytes ?? 0)} / {formatStorageSize(quota)}</span></span> }] : []),
  ];

  // The title names where you are; its menu switches team, or jumps to a folder above.
  const parts = path ? path.split('/') : [];
  const rootName = kind === 'personal' ? t('个人文件夹') : root?.name ?? t('团队文件夹');
  const places: MenuProps['items'] = parts.length > 1
    ? [rootName, ...parts.slice(0, -1)].map((name, index) => ({ key: String(index), label: name, onClick: () => setPath(parts.slice(0, index).join('/')) }))
    : !path && roots.length > 1 ? roots.map(item => ({ key: item.space_id, onClick: () => open(item.space_id, ''),
      label: <span className="jx-spaceUsage"><span>{item.name}</span>{item.permission === 'view' && <span>{t('仅可查看')}</span>}</span> })) : [];
  const name = parts[parts.length - 1] ?? rootName;
  const title = places.length ? <Dropdown trigger={['click']} menu={{ items: places, selectable: !path, selectedKeys: path ? [] : [selected] }}>
    <button type="button" className="jx-spacePlace" aria-label={path ? t('上级文件夹') : t('切换团队')}>{name}<ChevronsUpDown /></button>
  </Dropdown> : name;

  const row = (entry: SpaceEntry) => typeof editing === 'object' && editing?.path === entry.path
    ? <NameRow key={entry.path} initial={entry.name} folder={entry.is_directory} onCancel={() => setEditing(null)} onSave={next => {
      setEditing(null);
      void perform(() => moveSpaceEntry(selected, entry.path, joinPath(parentPath(entry.path), next)));
    }} />
    : <SpaceFileRow key={entry.path} entry={entry} current={openedPath === entry.path} bySize={bySize} menu={entryMenu(entry)}
      checked={picked ? picked.has(entry.path) : undefined}
      location={query && parentPath(entry.path) !== path ? parentPath(entry.path).slice(path ? path.length + 1 : 0) : undefined}
      onOpen={() => openEntry(entry)} onDownload={() => download(entry)}
      onCheck={() => setPicked(value => { const next = new Set(value); if (!next.delete(entry.path)) next.add(entry.path); return next; })} />;
  const section = (label: string | null, rows: SpaceEntry[]) => rows.length > 0 && <Section key={label ?? rows[0].path} title={label}>
    {images ? <SpaceImageGrid space={selected} entries={rows} menu={entryMenu} onOpen={openEntry} onDownload={download} /> : <List boxed>{rows.map(row)}</List>}
  </Section>;

  const fresh = sending.length > 0 ? entries.filter(entry => uploads.stored.has(entry.path)) : [];
  let groups: ReactNode;
  if (fresh.length) groups = <>{section(t('最近上传'), fresh)}{section(t('其他'), [...(images ? [] : folders), ...files].filter(entry => !fresh.includes(entry)))}</>;
  else if (bySize) groups = section(null, files);
  // 文件夹和文件放在同一个列表里：文件夹在前，每行自己带时间，不再按日期分组。
  else groups = section(null, [...(images ? [] : folders), ...files]);

  const empty = !pending && !files.length && (images || bySize || !folders.length) && !uploads.items.length && editing !== 'directory';
  const body = error ? <Blank inline error title={t('文件加载失败：{reason}', { reason: error.replace(/^Error: /, '') })} onRetry={reload} />
    : showSkeleton ? (images ? <ImageSkeleton /> : <ListSkeleton />)
    : pending ? <div aria-busy="true" />
    : !selected ? <Blank icon={<Users />} title={t('暂未加入任何团队')} />
    : !empty ? groups
    : query ? <Blank inline title={t('未找到“{name}”', { name: query })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} />
    : images ? <Blank icon={<Image />} title={t('暂无图片')} action={<Button onClick={() => setImages(false)}>{t('显示全部文件')}</Button>} />
    : writable ? <Blank onPick={pickFiles} title={t('将文件拖到这里，或点击上传')} />
    : <Blank icon={<FolderOpen />} title={t('文件夹为空')} />;

  const actions = picked ? <>
    <Button type="text" size="small" onClick={() => setPicked(new Set(entries.map(entry => entry.path)))}>{t('全选')}</Button>
    <Button type="text" size="small" onClick={() => setPicked(new Set(entries.filter(entry => !picked.has(entry.path)).map(entry => entry.path)))}>{t('反选')}</Button>
    <Button type="text" size="small" onClick={() => setPicked(null)}>{t('取消')}</Button>
  </> : <>
    {root?.permission === 'view' && <span className="jx-spaceReadOnly">{t('仅可查看')}</span>}
    {bySize && <Button type="text" size="small" onClick={() => setBySize(false)}>{t('按时间排序')}</Button>}
    <SearchAction value={query} onChange={setQuery} />
    <IconButton label={t('图片')} icon={<Image />} active={images} onClick={() => setImages(value => !value)} />
    {root?.kind === 'team' && root.permission === 'admin' && <SpacePermissions teamId={root.space_id.slice(5)} />}
    <MoreMenu items={menu} />
    {writable && (isMobile ? <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: [
      { key: 'file', icon: <FileUp />, label: t('上传文件'), onClick: pickFiles }, ...addItems,
    ] }}><Button type="text" shape="circle" className="jx-iconBtn" aria-label={t('新建或上传')} icon={<Plus />} /></Dropdown>
      : <Button type="primary" onClick={pickFiles}>{t('上传')}</Button>)}
  </>;

  return <section className="jx-space" aria-label={t('文件')} {...dropZoneProps}>
    {dragActive && <div className="jx-paneDrop" role="status"><span>{t('松开以上传到“{name}”', { name })}</span></div>}
    <input ref={fileInput} type="file" multiple hidden accept={images ? 'image/*' : undefined}
      onChange={event => { void uploads.upload(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
    <input ref={folderInput} type="file" multiple hidden {...{ webkitdirectory: '', directory: '' }}
      onChange={event => { void uploads.upload(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
    {isMobile && <FrameTop mobileHeader>
      {path && <IconButton label={t('返回')} icon={<ArrowLeft />} onClick={() => setPath(parentPath(path))} />}
      <strong className="jx-spaceMobileTitle">{title}</strong>{actions}
    </FrameTop>}
    <Page className={images ? 'jx-spacePage is-images' : 'jx-spacePage'} title={!isMobile && title} actions={!isMobile && actions}
      onBack={path && !isMobile ? () => setPath(parentPath(path)) : undefined}>
      {uploads.shortBytes > 0 && <AskCard title={t('存储空间不足，还需 {size}', { size: formatStorageSize(uploads.shortBytes) })} actions={<>
        <Button type="primary" onClick={() => { uploads.clearShort(); setImages(false); setBySize(true); }}>{t('清理文件')}</Button>
        <Button onClick={() => { uploads.clearShort(); pickFiles(); }}>{t('重新选择')}</Button>
      </>} />}
      {quota > 0 && left < quota * 0.2 && !bySize && !uploads.shortBytes && <Blank inline title={t('剩余空间 {size}', { size: formatStorageSize(left) })}
        action={<Button size="small" onClick={() => { setImages(false); setBySize(true); }}>{t('查看大文件')}</Button>} />}
      {uploads.items.length > 0 && <Section title={sending.length ? t('正在上传 {n} 个文件', { n: sending.length }) : t('上传失败')}
        extra={sending.length > 0 && <Button type="text" size="small" onClick={uploads.cancelAll}>{t('全部取消')}</Button>}>
        <List>{uploads.items.filter(item => item.state !== 'waiting').map(item => <Row key={item.id} icon={<FileGlyph name={item.name} />} title={item.name}
          error={item.state === 'failed'} detail={item.reason}
          end={item.state === 'failed' ? <IconButton label={t('移除')} icon={<X />} onClick={() => uploads.drop(item.id)} /> : <LoaderCircle className="jx-spin" />} />)}
          {uploads.items.some(item => item.state === 'waiting') && <Row muted title={t('等待上传 {n} 个', { n: uploads.items.filter(item => item.state === 'waiting').length })} />}
        </List>
      </Section>}
      {editing === 'directory' && <NameRow folder onCancel={() => setEditing(null)} onSave={next => {
        setEditing(null);
        void perform(() => createSpaceDirectory(selected, joinPath(path, next)));
      }} />}
      {body}
      {page?.next_cursor && !error && <Button type="text" className="jx-spaceMore" loading={loading} onClick={() => void loadMore()}>{t('加载更多')}</Button>}
      {picked && <div className="jx-spacePicked">
        <span>{t('已选 {n} 项，{size}', { n: pickedEntries.length, size: formatStorageSize(pickedFiles.reduce((sum, entry) => sum + entry.size, 0)) })}</span>
        <Button size="small" disabled={!pickedFiles.length} onClick={() => ask(pickedFiles)}>{t('基于所选文件提问')}</Button>
        {canEdit && !!moveItems(pickedEntries)?.length && <Dropdown trigger={['click']} disabled={!pickedEntries.length} menu={{ items: moveItems(pickedEntries) }}><Button size="small">{t('移动')}</Button></Dropdown>}
        {canEdit && <Button size="small" disabled={!pickedEntries.length} onClick={() => confirmRemove(pickedEntries)}>{t('删除')}</Button>}
        <Button size="small" type="primary" disabled={!pickedFiles.length} onClick={() => pickedFiles.forEach(download)}>{t('下载')}</Button>
      </div>}
    </Page>
  </section>;
}

function ImageSkeleton() {
  return <div className="jx-spaceImages" aria-hidden="true" aria-busy="true">
    {[180, 300, 120, 272, 150, 180].map((width, index) => <span key={index} className="jx-skeletonBlock" style={{ width, height: 168 }} />)}
  </div>;
}

async function askSpaceFiles(space: string, paths: string[]) {
  const files = await Promise.all(paths.map(path => referenceSpaceFile(space, path)));
  useChatStore.getState().newChat();
  useCatalogStore.getState().setPanel('chat');
  readComposer(chatDraftKey(useChatStore.getState().currentChatId)).addImportedSpaceFiles(files);
}

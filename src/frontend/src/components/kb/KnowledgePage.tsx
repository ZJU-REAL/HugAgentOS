import { useEffect, useState } from 'react';
import { Button, message, type MenuProps, Modal } from 'antd';
import { ArrowLeft, LoaderCircle, Plus, Pencil, Power, RefreshCw, Trash2, Library } from 'lucide-react';
import { rebuildKBWiki, reindexKBDocument, getKBWikiStatus, getWikiCapability, getWikiStats, deleteKBSpace } from '../../api';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { t } from '../../i18n';
import { useKbTab } from '../../routing/subPages';
import { useCatalogStore, useChatStore, useEditionStore } from '../../stores';
import { useAuthStore } from '../../stores/authStore';
import { chatDraftKey, readComposer } from '../../stores/composerStore';
import type { KBDocument, KBItem } from '../../types';
import { Blank, FrameTop, IconButton, List, MoreMenu, Page, Row, Split, ListSkeleton, SearchAction, Section, confirmDanger } from '../ui';
import { KbDocuments } from './KbDocuments';
import { KbDocumentView } from './KbDocumentView';
import { isFailedStatus, isPrivateKb, kbSummary } from './kbModel';
import { KbEditor } from './KbEditor';
import { IndexingConfigFields } from './IndexingConfigFields';
import { useIndexingConfig } from './useIndexingConfig';
import { KbTabs } from './KbTabs';
import { KbWiki } from './KbWiki';
import { useKbDocuments } from './useKbDocuments';
import { usePolling } from '../../hooks/usePolling';

const WIDTH = 288;
type View = 'documents' | 'wiki' | 'graph';

function askKb(item: KBItem) {
  useChatStore.getState().newChat();
  useCatalogStore.getState().setPanel('chat');
  readComposer(chatDraftKey(useChatStore.getState().currentChatId)).setInput(t('在知识库「{name}」中检索：', { name: item.name }));
}

/** 公共 / 私有知识库：左边选库，右边看文档、Wiki 和图谱。 */
export function KnowledgePage() {
  const isCE = useEditionStore(state => state.edition === 'ce');
  const tab = useKbTab();
  const isPrivate = isCE || tab === 'private';
  const catalog = useCatalogStore(state => state.catalog.kb) as KBItem[];
  const loading = useCatalogStore(state => state.catalogLoading);
  const selectedId = useCatalogStore(state => state.selectedId);
  const select = useCatalogStore(state => state.setSelectedId);
  const fetchCatalog = useCatalogStore(state => state.fetchCatalog);
  const user = useAuthStore(state => state.authUser);
  const visibilities = [...(user?.can_create_private_kb ? ['private' as const] : []), ...(!isCE && user?.can_create_public_kb ? ['public' as const] : [])];
  const isMobile = useIsMobileViewport();

  const items = catalog.filter(entry => isPrivateKb(entry) === isPrivate);
  const picked = items.find(entry => entry.id === selectedId);
  // 电脑上右栏不空着：没选就看第一个能用的
  const item = picked ?? (isMobile ? null : items.find(entry => entry.enabled) ?? items[0] ?? null);
  const kbId = item?.id ?? null;

  const [view, setView] = useState<View>('documents');
  const [doc, setDoc] = useState<KBDocument | null>(null);
  const [editing, setEditing] = useState<'new' | string | null>(null);
  const [reindexing, setReindexing] = useState<KBDocument | null>(null);
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 300);
    return () => clearTimeout(timer);
  }, [query]);
  useResetOnChange([kbId], () => { setView('documents'); setDoc(null); setQuery(''); setSearch(''); });
  useResetOnChange([isPrivate], () => setEditing(null));
  const listing = useKbDocuments(kbId, search);
  const { wiki, refresh: refreshWiki } = useKbWikiState(item);
  const hasWiki = !!wiki && (wiki.pages > 0 || wiki.generating);
  const changed = () => void fetchCatalog();

  const open = (id: string | null) => { setEditing(null); setDoc(null); select(id); };
  const menu = (entry: KBItem) => kbMenu(entry, {
    onEdit: () => { open(entry.id); setEditing(entry.id); },
    onRefresh: () => { changed(); if (entry.id === kbId) { void listing.reload(); refreshWiki(); } },
    onDeleted: () => { if (entry.id === kbId) open(null); changed(); },
  });
  const saved = (id?: string) => { setEditing(null); changed(); refreshWiki(); if (id) select(id); };

  async function buildWiki() {
    if (!item) return;
    try { await rebuildKBWiki(item.id); refreshWiki(); } catch (error) { void message.error(error instanceof Error ? error.message : t('Wiki 生成失败')); }
  }
  const notice = !item || !wiki ? null
    : wiki.generating ? <p className="jx-kbWikiNotice"><LoaderCircle className="jx-spin" />{t('Wiki 生成中，已生成 {n} 页', { n: wiki.pages })}</p>
    : !wiki.pages && item.source === 'local' && item.editable && listing.total > 0
      ? <Blank inline title={t('{n} 个文档尚未生成 Wiki', { n: listing.total })} action={<Button size="small" onClick={() => void buildWiki()}>{t('生成 Wiki')}</Button>} /> : null;

  const tabs = hasWiki ? <KbTabs value={view} onChange={setView} items={[{ key: 'documents', label: t('文档') }, { key: 'wiki', label: t('Wiki') }, { key: 'graph', label: t('图谱') }]} /> : <i className="jx-kbTopFill" />;
  const tools = item && <><Button type="text" size="small" onClick={() => askKb(item)}>{t('基于知识库提问')}</Button><MoreMenu items={menu(item)} /></>;
  const reindex = item && reindexing && <KbReindex kbId={item.id} doc={reindexing} onClose={() => setReindexing(null)} onStarted={() => { setDoc(null); void listing.reload(); }} />;

  if (item && doc) return <Split width={WIDTH} list={<Page className="jx-spacePage jx-kbSide">
    <header className="jx-kbSideHead"><IconButton label={t('返回')} icon={<ArrowLeft />} onClick={() => setDoc(null)} /><strong title={item.name}>{item.name}</strong></header>
    <List>{listing.documents.map(entry => <Row key={entry.id} className={isFailedStatus(entry.indexing_status) ? 'is-failed' : ''} title={<span title={entry.title}>{entry.title || entry.id}</span>}
      selected={entry.id === doc.id} onClick={() => setDoc(entry)} />)}</List>
  </Page>}>
    <KbDocumentView key={doc.id} item={item} doc={doc} offset={WIDTH} onBack={() => setDoc(null)} onReindex={() => setReindexing(doc)} />
    {reindex}
  </Split>;
  if (item && hasWiki && view !== 'documents') return <KbWiki key={item.id} item={item} view={view} width={WIDTH} tabs={tabs} tools={tools} onView={setView} onBack={() => setView('documents')} />;

  const editingItem = editing && editing !== 'new' ? items.find(entry => entry.id === editing) : undefined;
  return <>
    {/* 弹窗挂在 Split 外面：放进去会让手机上误以为右栏有内容 */}
    {editing === 'new' && <KbEditor visibilities={visibilities} onSaved={saved} onCancel={() => setEditing(null)} />}
    {editingItem && <KbEditor key={editingItem.id} item={editingItem} onSaved={saved} onCancel={() => setEditing(null)} />}
    <Split width={WIDTH} list={<KbLibraries items={items} loading={loading} isPrivate={isPrivate} selected={item?.id}
      onCreate={visibilities.length ? () => setEditing('new') : undefined} onSelect={open} menu={menu} />}>
      {item && <>
        <FrameTop offset={WIDTH} onBack={() => open(null)}>{tabs}{tools}</FrameTop>
        <KbDocuments key={item.id} item={item} listing={listing} query={query} setQuery={setQuery} onOpen={setDoc} onReindex={setReindexing} onChanged={changed} notice={notice} />
        {reindex}
      </>}
    </Split>
  </>;
}

interface KbLibrariesProps {
  items: KBItem[];
  loading: boolean;
  isPrivate: boolean;
  selected?: string;
  /** 没有权限新建就不给 */
  onCreate?: () => void;
  onSelect: (id: string) => void;
  menu: (item: KBItem) => MenuProps['items'];
}

function KbLibraries({ items, loading, isPrivate, selected, onCreate, onSelect, menu }: KbLibrariesProps) {
  const [query, setQuery] = useState('');
  const shown = items.filter(item => `${item.name} ${item.desc}`.toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned) || a.name.localeCompare(b.name, 'zh-CN'));
  const row = (item: KBItem) => <Row key={item.id} title={<span title={item.name}>{item.name}</span>} muted={!item.enabled} selected={item.id === selected} end={item.document_count ?? ''}
    onClick={() => onSelect(item.id)} actions={<MoreMenu items={menu(item)} />} />;
  const off = shown.filter(item => !item.enabled);
  return <Page className="jx-spacePage" title={isPrivate ? t('私有知识库') : t('公共知识库')} actions={<>
    {items.length > 0 && <SearchAction value={query} onChange={setQuery} placeholder={t('搜索知识库')} />}
    {onCreate && items.length > 0 && <IconButton label={t('新建知识库')} icon={<Plus />} onClick={onCreate} />}
  </>}>
    {loading && !items.length ? <ListSkeleton boxed />
      : !items.length ? <Blank icon={<Library />} title={isPrivate ? t('暂无知识库') : t('暂无公共知识库')}
        action={onCreate && <Button type="primary" icon={<Plus />} onClick={onCreate}>{t('新建知识库')}</Button>} />
      : !shown.length ? <Blank inline title={t('未找到“{name}”', { name: query.trim() })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} /> : null}
    {shown.length > off.length && <List boxed>{shown.filter(item => item.enabled).map(row)}</List>}
    {off.length > 0 && <Section title={t('已停用')}><List boxed>{off.map(row)}</List></Section>}
  </Page>;
}

function KbReindex({ kbId, doc, onStarted, onClose }: { kbId: string; doc: KBDocument; onStarted: () => void; onClose: () => void }) {
  const { fields, config, chunkMethod } = useIndexingConfig();
  const [adjusting, setAdjusting] = useState(false);
  const [busy, setBusy] = useState(false);
  async function start() {
    setBusy(true);
    try {
      await reindexKBDocument(kbId, doc.id, config, chunkMethod);
      onStarted();
      onClose();
    } catch (error) { void message.error(error instanceof Error ? error.message : t('重新解析失败')); } finally { setBusy(false); }
  }
  return <Modal open centered width={440} title={t('重新解析“{name}”？', { name: doc.title || doc.id })} onCancel={onClose} footer={<>
    {!adjusting && <Button type="text" onClick={() => setAdjusting(true)}>{t('调整分块参数')}</Button>}
    <Button type="text" onClick={onClose}>{t('取消')}</Button>
    <Button type="primary" loading={busy} onClick={() => void start()}>{t('重新解析')}</Button>
  </>}>
    <p>{t('现有分块将被替换，手动修改的内容会丢失。')}</p>
    {adjusting && <IndexingConfigFields s={fields} />}
  </Modal>;
}

function kbMenu(item: KBItem, actions: { onEdit: () => void; onRefresh: () => void; onDeleted: () => void }): MenuProps['items'] {
  const { toggleItem } = useCatalogStore.getState();
  const managed = item.editable || item.deletable || item.uploadable;
  const about = [kbSummary(item), ...(item.tags ?? [])].filter(Boolean).join('\n');
  return [
    ...(item.editable ? [{ key: 'edit', icon: <Pencil />, label: t('改名和简介'), onClick: actions.onEdit }] : []),
    { key: 'power', icon: <Power />, label: item.enabled ? t('停用') : t('启用'), onClick: () => void toggleItem('kb', item.id, !item.enabled) },
    { key: 'refresh', icon: <RefreshCw />, label: t('刷新'), onClick: actions.onRefresh },
    ...(item.deletable ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmDanger({
      title: t('删除“{name}”？', { name: item.name }), content: item.document_count ? t('其中 {n} 个文档将一并删除，此操作无法恢复。', { n: item.document_count }) : t('此操作无法恢复。'),
      onOk: async () => {
        try { await deleteKBSpace(item.id); actions.onDeleted(); } catch (error) { void message.error(error instanceof Error ? error.message : t('删除失败')); }
      },
    }) }] : []),
    ...(!managed && about ? [{ type: 'divider' as const }, { key: 'about', disabled: true, label: <span className="jx-kbAbout">{about}</span> }] : []),
  ];
}

interface WikiState { kbId: string; pages: number; generating: boolean }

// 部署是否支持 Wiki 不会在页面打开期间变化：只问一次，失败了下次再问。
let capability: Promise<boolean> | null = null;
const wikiSupported = () => capability ??= getWikiCapability().then(value => !!value.supports_wiki, error => { capability = null; throw error; });

/** 这个库有没有 Wiki、是不是正在整理。还没问到后端时是 null，不当成「没有」。 */
function useKbWikiState(item: KBItem | null) {
  const [supported, setSupported] = useState(false);
  const [state, setState] = useState<WikiState | null>(null);
  const [revision, setRevision] = useState(0);
  const kbId = item?.id;
  const capable = supported && !!item?.capabilities?.wiki;
  const local = item?.source === 'local';
  useEffect(() => {
    let active = true;
    wikiSupported().then(value => { if (active) setSupported(value); }, () => undefined);
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (!kbId || !capable) return;
    let active = true;
    void Promise.allSettled([getWikiStats(kbId), local ? getKBWikiStatus(kbId) : null]).then(([stats, status]) => {
      // 失败时保留上一次已知值，绝不清零——清零会让已经有上百页的库退回「还没整理」
      if (active) setState(value => ({ kbId,
        pages: stats.status === 'fulfilled' ? stats.value.total_pages || 0 : value?.kbId === kbId ? value.pages : 0,
        generating: status.status === 'fulfilled' ? !!status.value?.generating : value?.kbId === kbId && value.generating }));
    });
    return () => { active = false; };
  }, [kbId, capable, local, revision]);
  const current = capable && state?.kbId === kbId ? state : null;
  const refresh = () => setRevision(value => value + 1);
  usePolling(refresh, { interval: 10000, enabled: !!current?.generating });
  return { wiki: current, refresh };
}

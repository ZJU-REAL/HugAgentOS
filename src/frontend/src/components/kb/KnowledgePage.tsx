import { useEffect, useState } from 'react';
import { Button, message } from 'antd';
import { ArrowLeft, LoaderCircle } from 'lucide-react';
import { rebuildKBWiki } from '../../api';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { t } from '../../i18n';
import { useKbTab } from '../../routing/subPages';
import { useCatalogStore, useChatStore, useEditionStore } from '../../stores';
import { useAuthStore } from '../../stores/authStore';
import { chatDraftKey, readComposer } from '../../stores/composerStore';
import type { KBDocument, KBItem } from '../../types';
import { Blank, FrameTop, IconButton, List, MoreMenu, Page, Row, Split } from '../ui';
import { KbDocuments } from './KbDocuments';
import { KbDocumentView } from './KbDocumentView';
import { isFailedStatus, isPrivateKb } from './kbModel';
import { KbEditor } from './KbEditor';
import { KbLibraries } from './KbLibraries';
import { KbReindex } from './KbReindex';
import { KbTabs } from './KbTabs';
import { KbWiki } from './KbWiki';
import { useKbDocuments } from './useKbDocuments';
import { useKbWikiState } from './useKbWikiState';
import { kbMenu } from './kbMenu';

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
  const editor = visibilities.length > 0 && <KbEditor visibilities={visibilities} onSaved={saved} />;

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

  const creating = editing === 'new' && items.length > 0;
  return <Split width={WIDTH} list={<KbLibraries items={items} loading={loading} isPrivate={isPrivate} selected={creating ? undefined : item?.id}
    onCreate={visibilities.length ? () => setEditing('new') : undefined} onSelect={open} menu={menu} editor={editor} />}>
    {creating ? <div className="jx-kbEditorPane"><KbEditor visibilities={visibilities} onSaved={saved} onCancel={() => setEditing(null)} /></div>
      : item && <>
        <FrameTop offset={WIDTH} onBack={() => open(null)}>{tabs}{tools}</FrameTop>
        {editing === item.id && <div className="jx-kbEditorPane"><KbEditor key={item.id} item={item} onSaved={saved} onCancel={() => setEditing(null)} /></div>}
        <KbDocuments key={item.id} item={item} listing={listing} query={query} setQuery={setQuery} onOpen={setDoc} onReindex={setReindexing} onChanged={changed} notice={notice} />
        {reindex}
      </>}
  </Split>;
}

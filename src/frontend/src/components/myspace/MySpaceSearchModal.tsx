import { useEffect, useRef, useState } from 'react';
import { Input, Modal, type InputRef } from 'antd';
import { Search } from 'lucide-react';
import { getFavoriteChats, listChatShares } from '../../api';
import { t } from '../../i18n';
import { useCatalogStore } from '../../stores/catalogStore';
import { useCanvasStore } from '../../stores/canvasStore';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import type { ResourceItem } from '../../types';
import { formatDateKey } from '../../utils/date';
import { highlightKeyword } from '../../utils/highlight';
import { List, ListSkeleton, Row } from '../ui';
import { searchSpaceFiles } from './spaceFilesApi';

interface Hit { key: string; title: string; from: string; open: () => void }

const PER_GROUP = 20;
const DEBOUNCE_MS = 300;

/** 我的空间的搜索：文件、知识库、收藏和分享排在一个列表里，行尾写来自哪里。 */
export function MySpaceSearchModal({ onOpenChat, onPreviewFile }: { onOpenChat: (chatId: string) => void; onPreviewFile: (item: ResourceItem) => void }) {
  const { searchOpen, closeSearch, globalQuery, setGlobalQuery, setTab } = useMySpaceStore();
  const kbs = useCatalogStore(state => state.catalog.kb);
  const tabs = useCanvasStore(state => state.tabs);
  /** 结果带上它对应的查询词：与当前输入不一致就说明还在路上 */
  const [result, setResult] = useState<{ query: string; hits: Hit[] }>({ query: '', hits: [] });
  const inputRef = useRef<InputRef>(null);
  const keyword = globalQuery.trim();
  const actions = useRef({ onOpenChat, onPreviewFile, setTab });
  useEffect(() => { actions.current = { onOpenChat, onPreviewFile, setTab }; });

  useEffect(() => {
    if (!searchOpen || !keyword) return;
    const abort = new AbortController();
    const timer = window.setTimeout(() => {
      void (async () => {
        const has = (text?: string | null) => !!text && text.toLowerCase().includes(keyword.toLowerCase());
        const [files, favorites, shares] = await Promise.all([
          searchSpaceFiles(keyword, PER_GROUP, abort.signal).catch(() => []),
          getFavoriteChats({ keyword, page_size: PER_GROUP }).then(value => value.items).catch(() => []),
          listChatShares().catch(() => []),
        ]);
        if (abort.signal.aborted) return;
        setResult({ query: keyword, hits: [
          ...files.map(item => ({ key: `file-${item.id}`, title: item.name, from: item.source_chat_title || t('云文档'), open: () => actions.current.onPreviewFile(item) })),
          ...kbs.filter(kb => has(kb.name) || has(kb.desc)).slice(0, PER_GROUP).map(kb => ({ key: `kb-${kb.id}`, title: kb.name, from: t('知识库'), open: () => {
            const { visibility, is_public: isPublic } = kb as { visibility?: string; is_public?: boolean };
            actions.current.setTab('kb', visibility === 'private' || (!visibility && !isPublic) ? 'private' : 'public');
            useCatalogStore.getState().setSelectedId(kb.id);
          } })),
          ...favorites.filter(item => item.source_chat_id).map(item => ({ key: `fav-${item.id}`, title: item.name, from: t('收藏'), open: () => actions.current.onOpenChat(item.source_chat_id!) })),
          ...shares.filter(share => has(share.title)).slice(0, PER_GROUP).map(share => ({ key: `share-${share.share_id}`, title: share.title,
            from: share.status === 'expired' ? t('分享 · 已失效') : share.expires_at ? t('分享 · {date} 到期', { date: formatDateKey(share.expires_at).slice(5) }) : t('分享'),
            open: () => { window.open(share.preview_url, '_blank', 'noopener'); } })),
        ] });
      })();
    }, DEBOUNCE_MS);
    return () => { window.clearTimeout(timer); abort.abort(); };
  }, [searchOpen, keyword, kbs]);

  const recent: Hit[] = tabs.flatMap(tab => tab.kind === 'file' && tab.artifact.space ? [{ key: tab.id, title: tab.artifact.name, from: t('最近打开'),
    open: () => useCanvasStore.getState().openCanvas(tab.artifact) }] : []).reverse();
  const hits = keyword ? result.hits : recent;
  const pending = !!keyword && result.query !== keyword;
  const pick = (hit: Hit) => { closeSearch(); hit.open(); };

  return <Modal open={searchOpen} onCancel={closeSearch} footer={null} closable={false} width={560} destroyOnHidden className="jx-spaceSearch"
    afterOpenChange={open => { if (open) inputRef.current?.focus(); }} aria-label={t('搜索我的空间')} style={{ top: 96 }}>
    <Input ref={inputRef} variant="borderless" prefix={<Search />} placeholder={t('搜索文件、知识库、收藏和分享')} value={globalQuery}
      onChange={event => setGlobalQuery(event.target.value)} onPressEnter={() => { if (!pending && hits[0]) pick(hits[0]); }} />
    {pending ? <ListSkeleton rows={3} />
      : hits.length ? <List>{hits.map(hit => <Row key={hit.key} title={highlightKeyword(hit.title, keyword)} end={hit.from} onClick={() => pick(hit)} />)}</List>
      : keyword && <p role="status">{t('未找到“{name}”', { name: keyword })}</p>}
  </Modal>;
}

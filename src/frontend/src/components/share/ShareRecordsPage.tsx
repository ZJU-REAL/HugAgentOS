import { useCallback, useEffect, useState } from 'react';
import { Button, message, type MenuProps } from 'antd';
import { Ban, Copy, Globe, Hash, Link, MessageCircle, RefreshCw, Settings2, Trash2 } from 'lucide-react';
import { deleteChatShare, listChatShares, listSites, restoreChatShare, revokeChatShare, type ChatShareRecord, type SiteItem } from '../../api';
import { getSiteVisibilityTag } from '../../editionSiteVisibility';
import { t } from '../../i18n';
import { useCatalogStore, useChatStore } from '../../stores';
import { copyToClipboard } from '../../utils/clipboard';
import { formatDateKey, parseServerTime } from '../../utils/date';
import { undoToast } from '../common/undoToast';
import { Blank, confirmDanger, IconButton, List, ListSkeleton, MoreMenu, Page, Row, SearchAction, Section } from '../ui';

const openTab = (url: string) => window.open(url, '_blank', 'noopener,noreferrer');
const inTime = (share: ChatShareRecord) => !share.expires_at || parseServerTime(share.expires_at) > Date.now();
const expiry = (share: ChatShareRecord) => share.expires_at ? t('{date} 到期', { date: formatDateKey(share.expires_at).slice(5) }) : t('长期有效');
async function copy(text: string, done: string) {
  if (await copyToClipboard(text)) void message.success(done); else void message.error(t('复制失败，请手动复制'));
}
const copyLink = (url: string) => void copy(new URL(url, window.location.origin).toString(), t('链接已复制'));

export default function ShareRecordsPage() {
  const [shares, setShares] = useState<ChatShareRecord[] | null>(null);
  const [sites, setSites] = useState<SiteItem[]>([]);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const read = useCallback(() => {
    listChatShares().then(setShares, reason => setError(reason instanceof Error ? reason.message : String(reason)));
    listSites().then(result => setSites(result.items), () => setSites([]));
  }, []);
  useEffect(read, [read]);
  const load = () => { setError(''); read(); };

  const patch = (id: string, change: Partial<ChatShareRecord>) => setShares(value => value && value.map(share => share.share_id === id ? { ...share, ...change } : share));
  const attempt = (run: () => Promise<void>) => void run().catch(reason => message.error(reason instanceof Error ? reason.message : String(reason)));
  const restore = (share: ChatShareRecord) => attempt(async () => {
    await restoreChatShare(share.share_id);
    patch(share.share_id, { status: 'valid', revoked: false });
  });
  const revoke = (share: ChatShareRecord) => attempt(async () => {
    await revokeChatShare(share.share_id);
    patch(share.share_id, { status: 'expired', revoked: true });
    undoToast(t('已终止访问，有效期内可重新启用'), () => restore(share));
  });
  const remove = (share: ChatShareRecord) => confirmDanger({
    title: t('删除分享“{name}”？', { name: share.title || t('未命名分享') }), content: t('删除后链接立即失效，此操作无法恢复。'),
    onOk: async () => {
      try {
        await deleteChatShare(share.share_id);
        setShares(value => value && value.filter(item => item.share_id !== share.share_id));
      } catch (reason) { void message.error(reason instanceof Error ? reason.message : t('删除失败')); }
    },
  });
  const openChat = (share: ChatShareRecord) => {
    useCatalogStore.getState().setPanel('chat');
    useChatStore.getState().setCurrentChatId(share.chat_id);
    useChatStore.getState().setPendingScrollMessageTs(share.origin_message_ts ?? null);
  };
  const menu = (share: ChatShareRecord): MenuProps['items'] => [
    ...(share.status !== 'valid' && share.revoked && inTime(share) ? [{ key: 'restore', icon: <Link />, label: t('重新启用'), onClick: () => restore(share) }] : []),
    { key: 'chat', icon: <MessageCircle />, label: t('查看原对话'), onClick: () => openChat(share) },
    { key: 'id', icon: <Hash />, label: t('复制分享 ID'), onClick: () => void copy(share.share_id, t('分享 ID 已复制')) },
    { type: 'divider' },
    ...(share.status === 'valid' ? [{ key: 'revoke', icon: <Ban />, label: t('终止访问'), onClick: () => revoke(share) }] : []),
    { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => remove(share) },
  ];
  const copyButton = (url: string) => <IconButton label={t('复制链接')} icon={<Copy />} onClick={() => copyLink(url)} />;

  const keyword = query.trim().toLowerCase();
  const shown = (shares ?? []).filter(share => `${share.title} ${share.share_id}`.toLowerCase().includes(keyword))
    .sort((a, b) => parseServerTime(b.created_at) - parseServerTime(a.created_at));
  const valid = shown.filter(share => share.status === 'valid');
  const ended = shown.filter(share => share.status !== 'valid');
  const shownSites = sites.filter(site => site.title.toLowerCase().includes(keyword));
  return <div className="jx-space"><Page className="jx-spacePage" title={t('分享记录')} actions={<>
    <SearchAction value={query} onChange={setQuery} placeholder={t('搜索名称或分享 ID')} />
    <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={load} />
  </>}>
    {error ? <Blank inline error title={t('分享记录加载失败：{reason}', { reason: error })} onRetry={load} />
      : !shares ? <ListSkeleton />
      : !shown.length && !shownSites.length ? (keyword
        ? <Blank inline title={t('未找到“{name}”', { name: query.trim() })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} />
        : <Blank icon={<Link />} title={t('暂无分享记录')} />) : null}
    {valid.length > 0 && <Section title={t('对话')}><List boxed>{valid.map(share => <Row key={share.share_id} title={share.title || t('未命名分享')}
      detail={expiry(share)} end={t('{n} 次', { n: (share.view_count ?? 0).toLocaleString() })} onClick={() => openTab(share.preview_url)}
      actions={<>{copyButton(share.preview_url)}<MoreMenu items={menu(share)} /></>} />)}</List></Section>}
    {shownSites.length > 0 && <Section title={t('站点')}><List boxed>{shownSites.map(site => <Row key={site.site_id} title={site.title}
      detail={[getSiteVisibilityTag(site.visibility).label, site.has_password && t('有密码')].filter(Boolean).join(t('，'))}
      end={t('{n} 次', { n: site.view_count.toLocaleString() })} onClick={() => openTab(site.url)}
      actions={<>{copyButton(site.url)}<MoreMenu items={[
        { key: 'open', icon: <Globe />, label: t('打开站点'), onClick: () => openTab(site.url) },
        { key: 'manage', icon: <Settings2 />, label: t('管理站点'), onClick: () => useCatalogStore.getState().setPanel('sites') },
      ]} /></>} />)}</List></Section>}
    {ended.length > 0 && <Section title={t('已失效')}><List boxed>{ended.map(share => <Row key={share.share_id} muted title={share.title || t('未命名分享')}
      end={share.revoked && inTime(share) ? t('已终止') : t('已过期')} actions={<MoreMenu items={menu(share)} />} />)}</List></Section>}
  </Page></div>;
}

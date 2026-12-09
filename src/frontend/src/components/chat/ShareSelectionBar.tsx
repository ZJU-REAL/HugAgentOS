import { useState } from 'react';
import { Button, Segmented, message } from 'antd';
import { Link } from 'lucide-react';
import { useChatStore } from '../../stores';
import { copyToClipboard } from '../../utils/clipboard';
import { formatDate } from '../../utils/date';
import { t } from '../../i18n';
import type { ChatAreaProps } from './ChatArea';
import { Spinner } from './ComposerStrip';

type Expiry = '3d' | '15d' | '3m' | 'permanent';
type Share = Awaited<ReturnType<ChatAreaProps['createChatShare']>>;

/** 选好要分享的内容后生成链接，占住输入框的位置；链接就在原地复制。 */
export function ShareSelectionBar({ chatId, createChatShare }: { chatId: string; createChatShare: ChatAreaProps['createChatShare'] }) {
  const selected = useChatStore((s) => s.selectedShareMessageUids);
  const clear = useChatStore((s) => s.clearShareSelection);
  const selectAll = useChatStore((s) => s.startShareSelectionWithAll);
  const [expiry, setExpiry] = useState<Expiry>('15d');
  const [state, setState] = useState<'idle' | 'creating' | 'failed' | Share>('idle');

  const create = async () => {
    setState('creating');
    try {
      setState(await createChatShare(chatId, Array.from(selected), expiry));
    } catch {
      setState('failed');
    }
  };
  if (state === 'creating') return <div className="jx-composerWrap jx-shareBar" role="status"><Spinner /><span>{t('正在生成链接')}</span></div>;
  if (state === 'failed') {
    return <div className="jx-composerWrap jx-shareBar" role="alert"><span className="is-error">{t('链接生成失败')}</span>
      <Button size="small" onClick={() => { void create(); }}>{t('重试')}</Button>
      <Button type="text" onClick={clear}>{t('取消')}</Button></div>;
  }
  if (typeof state === 'object') {
    const url = new URL(state.preview_url, window.location.origin).toString();
    return <div className="jx-composerWrap jx-shareBar">
      <Link /><span className="jx-shareBar-url" title={url}>{url.replace(/^https?:\/\//, '')}</span>
      <small>{state.expires_at ? t('{time}失效', { time: formatDate(state.expires_at) }) : t('长期有效')}</small>
      <div className="jx-shareBar-actions">
        <Button type="text" onClick={clear}>{t('关闭')}</Button>
        <Button type="text" href={url} target="_blank" rel="noopener">{t('打开')}</Button>
        <Button type="primary" onClick={() => {
          void copyToClipboard(url).then((ok) => { if (ok) message.success(t('已复制')); else message.error(t('复制失败')); });
        }}>{t('复制链接')}</Button>
      </div>
    </div>;
  }
  return <div className="jx-composerWrap jx-shareBar">
    <span>{t('已选 {n} 条', { n: selected.size })}</span>
    <Button type="text" size="small" onClick={() => selectAll(
      (useChatStore.getState().store.chats[chatId]?.messages ?? []).filter((m) => !m.isStreaming).map((m) => m.uid),
    )}>{t('全选')}</Button>
    <div className="jx-shareBar-actions">
      <small>{t('有效期')}</small>
      <Segmented<Expiry> value={expiry} onChange={(value) => setExpiry(value)} options={[
        { value: '3d', label: t('3 天') }, { value: '15d', label: t('15 天') },
        { value: '3m', label: t('3 个月') }, { value: 'permanent', label: t('长期') },
      ]} />
      <Button type="text" onClick={clear}>{t('取消')}</Button>
      <Button type="primary" disabled={selected.size === 0} onClick={() => { void create(); }}>{t('生成链接')}</Button>
    </div>
  </div>;
}

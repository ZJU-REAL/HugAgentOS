import { useState } from 'react';
import { Button, Input } from 'antd';
import { ArrowLeft, Check, ChevronLeft, ChevronRight, Pencil, RotateCw, SquarePen, Trash2 } from 'lucide-react';
import { SkeletonLines } from '../../common/LoadState';
import { Blank, IconButton, Row, confirmDanger } from '../../ui';
import { PersonalComposer } from '../conversation/PersonalComposer';
import { PersonalMessageRow } from '../conversation/PersonalMessageRow';
import { useConversationScroll } from '../conversation/useConversationScroll';
import { t } from '../../../i18n';
import type { DeviceChat, DeviceSessionsState } from './useDeviceSessions';

/** The side panel while a computer's conversations are open. */
export function DeviceSessionList({ name, sessions, onBack }: { name: string; sessions: DeviceSessionsState; onBack: () => void }) {
  const [renaming, setRenaming] = useState<DeviceChat>();
  const { chats, chat, busy, page, more } = sessions;
  async function rename() {
    if (renaming?.title.trim() && await sessions.rename(renaming, renaming.title.trim())) setRenaming(undefined);
  }
  const remove = (item: DeviceChat) => confirmDanger({ title: t('删除“{name}”？', { name: item.title }), content: t('{device} 上的该会话将被删除，且无法恢复。', { device: name }), onOk: async () => { await sessions.remove(item); } });
  return <>
    <header className="pa-side-head"><IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} /><span>{t('{name} 上的会话', { name })}</span></header>
    {!chats ? (sessions.error ? <Blank error title={sessions.error} action={<Button size="small" onClick={sessions.reload}>{t('重试')}</Button>} /> : <SkeletonLines rows={4} />)
      : !chats.length ? <Blank title={t('暂无会话')} action={<Button size="small" disabled={busy} onClick={sessions.create}>{t('新建对话')}</Button>} />
      : chats.map(item => renaming?.chat_id === item.chat_id
        ? <div className="pa-inline" key={item.chat_id}><Input autoFocus aria-label={t('会话名称')} value={renaming.title} disabled={busy} onChange={event => setRenaming({ ...item, title: event.target.value })}
          onPressEnter={() => void rename()} onKeyDown={event => { if (event.key === 'Escape') setRenaming(undefined); }} />
          <IconButton label={t('保存')} icon={<Check />} disabled={busy} onClick={() => void rename()} /></div>
        : <Row key={item.chat_id} title={item.title || t('无标题')} selected={chat?.chat_id === item.chat_id} onClick={() => sessions.select(item)}
          actions={<><IconButton label={t('重命名')} icon={<Pencil />} onClick={() => setRenaming(item)} /><IconButton label={t('删除')} icon={<Trash2 />} onClick={() => remove(item)} /></>} />)}
    {chats && <footer className="pa-side-foot">
      {(page > 1 || more) && <>
        <IconButton label={t('上一页')} icon={<ChevronLeft />} disabled={busy || page === 1} onClick={() => sessions.turn(page - 1)} />
        <span>{t('第 {n} 页', { n: page })}</span>
        <IconButton label={t('下一页')} icon={<ChevronRight />} disabled={busy || !more} onClick={() => sessions.turn(page + 1)} /></>}
      <span className="pa-grow" />
      <IconButton label={t('刷新')} icon={<RotateCw />} disabled={busy} onClick={sessions.reload} />
      <IconButton label={t('新建对话')} icon={<SquarePen />} disabled={busy} onClick={sessions.create} />
    </footer>}
  </>;
}

const noOlder = async () => {};

/** One of the computer's conversations in the place of the agent's own. */
export function DeviceConversation({ sessions }: { sessions: DeviceSessionsState }) {
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const { setViewport, setContent, setDock, onScroll, stickToBottom } = useConversationScroll({ firstId: sessions.messages[0]?.message_id, hasOlder: false, loadingOlder: false, loadOlder: noOlder });
  async function send() {
    if (!text.trim() || sending) return;
    setSending(true);
    stickToBottom();
    if (await sessions.send(text.trim())) setText('');
    setSending(false);
  }
  return <div ref={setViewport} className="pa-messages" onScroll={onScroll}>
    <div ref={setContent} className="pa-messages-inner" role="log" aria-busy={sessions.busy}>
      {sessions.busy && !sessions.messages.length && <SkeletonLines rows={4} />}
      {sessions.messages.filter(row => row.content).map(row => <PersonalMessageRow key={row.message_id}
        row={{ id: row.message_id, seq: row.chat_seq, role: row.role === 'user' ? 'user' : 'assistant', content: row.content, work_item_ids: [], task_links: [] }} />)}
    </div>
    <div ref={setDock} className="pa-dock">
      <PersonalComposer label={t('发送消息')} placeholder={sessions.running ? t('追加任务') : t('发送到这台电脑')} value={text} onChange={setText} onSend={() => void send()}
        onStop={sessions.running ? sessions.stop : undefined} sending={sending} error={sessions.error} onRetry={sessions.reload} />
    </div>
  </div>;
}

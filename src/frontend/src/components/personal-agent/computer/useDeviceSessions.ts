import { useCallback, useEffect, useRef, useState } from 'react';
import { personalApi, errorText } from '../api';
import { subscribePersonalChanges, waitForTopic } from '../shared/liveFeed';
import { t } from '../../../i18n';

export interface DeviceChat { chat_id: string; title: string }
interface Message { message_id: string; role: string; content: string; chat_seq: number }
interface Receipt { id?: string; status: string; result: unknown; deadline?: number }

/** The conversations on one linked computer: its list, the one being read, and what can be done to them. */
export function useDeviceSessions(target: string | undefined) {
  const [chats, setChats] = useState<DeviceChat[]>();
  const [page, setPage] = useState(1);
  const [more, setMore] = useState(false);
  const [chat, setChat] = useState<DeviceChat>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState<{ id: string; chatId: string }>();
  const alive = useRef(true);
  const refreshing = useRef(new Set<string>());
  const again = useRef(new Set<string>());
  const selectedId = useRef<string | undefined>(undefined);
  selectedId.current = chat?.chat_id;

  const operation = useCallback(async (operation: string, args: Record<string, unknown> = {}) => {
    let receipt = await personalApi.sessionOperation<Receipt>({ target, operation, args, request_key: crypto.randomUUID() });
    const end = Date.now() + 35000;
    const waiting = () => ['queued', 'sent'].includes(receipt.status) && alive.current && Date.now() < end;
    // The server signals when the computer's receipt lands. Listening starts before each read, so a receipt that
    // lands in between is not missed.
    while (waiting()) {
      const stop = new AbortController();
      const signalled = waitForTopic('operation:' + receipt.id, end - Date.now(), stop.signal);
      receipt = await personalApi.sessionOperation<Receipt>(undefined, receipt.id);
      if (waiting()) await signalled;
      stop.abort();
    }
    const unconfirmed = t('上一操作未确认，请检查会话（{id}）', { id: receipt.id || '' });
    if (receipt.status !== 'completed') throw new Error(unconfirmed);
    if (receipt.result && typeof receipt.result === 'object' && ('error' in receipt.result || 'outcome_unknown' in receipt.result)) throw new Error(unconfirmed);
    return receipt.result;
  }, [target]);
  const act = useCallback(async (action: () => Promise<void>) => {
    setBusy(true); setError('');
    try { await action(); return true; } catch (exc) { if (alive.current) setError(errorText(exc)); return false; }
    finally { if (alive.current) setBusy(false); }
  }, []);
  const load = useCallback(async (requestedPage = 1) => {
    const result = await operation('chat.list', { page: requestedPage, page_size: 100 }) as { items: DeviceChat[]; pagination: { has_next: boolean } };
    if (alive.current) { setChats(result.items); setPage(requestedPage); setMore(result.pagination.has_next); }
  }, [operation]);
  const refresh = useCallback(async (id: string): Promise<void> => {
    // A change signalled during a read is read again once that read ends, not dropped.
    if (refreshing.current.has(id)) { again.current.add(id); return; }
    refreshing.current.add(id);
    try {
      const history = await operation('chat.history', { chat_id: id, page_size: 100, order: 'desc' }) as { items: Message[] };
      const active = await operation('run.active', { chat_id: id }) as { run_id?: string } | null;
      if (alive.current && selectedId.current === id) {
        setMessages([...history.items].sort((a, b) => a.chat_seq - b.chat_seq));
        setRun(active?.run_id ? { id: active.run_id, chatId: id } : undefined);
      }
    } finally {
      refreshing.current.delete(id);
      if (again.current.delete(id) && alive.current && selectedId.current === id) await refresh(id);
    }
  }, [operation]);

  useEffect(() => {
    if (!target) return;
    alive.current = true;
    void act(() => load());
    return () => { alive.current = false; setChats(undefined); setChat(undefined); setMessages([]); setRun(undefined); };
  }, [target, act, load]);
  const chatId = chat?.chat_id;
  useEffect(() => { if (chatId) void act(() => refresh(chatId)); }, [chatId, act, refresh]);
  // The computer reports its own chat changes; only what changed is read again, and everything after a reconnect.
  const pageRef = useRef(page);
  pageRef.current = page;
  useEffect(() => {
    if (!target) return;
    return subscribePersonalChanges(signal => {
      const failed = (exc: unknown) => { if (alive.current) setError(errorText(exc)); };
      const selected = selectedId.current;
      if (signal.type === 'down') return;
      const all = signal.type === 'ready';
      if (all || signal.topics.includes(target)) void load(pageRef.current).catch(failed);
      if (selected && (all || signal.topics.includes(target + ':' + selected))) void refresh(selected).catch(failed);
    });
  }, [target, load, refresh]);

  return {
    chats, chat, messages, page, more, error, busy, running: !!run && run.chatId === chatId,
    select: (next: DeviceChat) => { if (next.chat_id === chatId) return; setMessages([]); setRun(undefined); setChat(next); },
    turn: (to: number) => void act(() => load(to)),
    create: () => void act(async () => { const created = await operation('chat.create', { title: t('新对话') }) as DeviceChat; await load(); setMessages([]); setChat(created); }),
    rename: (item: DeviceChat, title: string) => act(async () => { await operation('chat.update', { chat_id: item.chat_id, title }); if (item.chat_id === selectedId.current) setChat({ ...item, title }); await load(page); }),
    remove: (item: DeviceChat) => act(async () => { await operation('chat.delete', { chat_id: item.chat_id }); if (item.chat_id === selectedId.current) { setChat(undefined); setMessages([]); } await load(); }),
    send: (text: string) => act(async () => {
      if (!chat) return;
      if (run?.chatId === chat.chat_id) await operation('run.steer', { run_id: run.id, message: text, steer_id: crypto.randomUUID(), delivery_mode: 'followUp' });
      else { const started = await operation('chat.send', { chat_id: chat.chat_id, message: text }) as { run_id: string }; if (selectedId.current === chat.chat_id) setRun({ id: started.run_id, chatId: chat.chat_id }); }
      await refresh(chat.chat_id);
    }),
    stop: () => void act(async () => { if (run && chat) { await operation('run.cancel', { run_id: run.id }); await refresh(chat.chat_id); } }),
    reload: () => void act(async () => { await load(page); if (selectedId.current) await refresh(selectedId.current); }),
  };
}
export type DeviceSessionsState = ReturnType<typeof useDeviceSessions>;

import { useEffect, useRef, useState } from 'react';
import { getSession } from '../../api';
import { reloadChatHistory } from '../../hooks/chatHistoryLoader';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { t } from '../../i18n';
import { useChatStore } from '../../stores';
import { ConversationView } from '../chat/ConversationView';
import { Blank, ListSkeleton } from '../ui';

const noExport = async () => {};

/** 只看不聊：在列表旁边读一段对话。 */
export function ConversationPreview({ chatId, onContinue }: { chatId: string; onContinue: () => void }) {
  const [state, setState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [attempt, setAttempt] = useState(0);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const chatListRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  useResetOnChange([chatId, attempt], () => setState('loading'));
  useEffect(() => {
    let active = true;
    void (async () => {
      const chats = useChatStore.getState();
      if (!chats.store.chats[chatId]) {
        const chat = await getSession(chatId);
        if (!active) return;
        chats.updateStore(value => ({ ...value, chats: { ...value.chats, [chatId]: chat } }));
      }
      if (!await reloadChatHistory(chatId)) throw new Error(chatId);
      if (active) setState('ready');
    })().catch(() => { if (active) setState('failed'); });
    return () => { active = false; };
  }, [chatId, attempt]);
  if (state === 'loading') return <div className="jx-spacePreviewState"><ListSkeleton rows={4} /></div>;
  if (state === 'failed') return <div className="jx-spacePreviewState"><Blank inline error title={t('对话加载失败')}
    onRetry={() => setAttempt(value => value + 1)} /></div>;
  return <ConversationView key={chatId} chatId={chatId} variant="compact" className="jx-spacePreview" composerOverride={<></>}
    send={onContinue} exportChatRecord={noExport} handleFileSelect={() => {}} removeFile={() => {}}
    inputRef={inputRef} fileInputRef={fileInputRef} chatListRef={chatListRef} messagesEndRef={messagesEndRef} />;
}

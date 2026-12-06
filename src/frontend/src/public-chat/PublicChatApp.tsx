import { PublicFilePreview } from './PublicFilePreview';
import { useEffect, useState } from 'react';
import { useParams } from 'react-router';
import { useShallow } from 'zustand/react/shallow';
import { Button, Dropdown } from 'antd';
import { Clock, Plus } from 'lucide-react';
import { apiRequest, unwrapData } from '../api';
import { setPublicChatCredential } from '../publicChatTransport';
import { useChatViewport } from '../hooks/useChatViewport';
import { useComposerFiles } from '../hooks/useComposerFiles';
import { getApiUrl } from '../api';
import { useModelCapabilitiesStore } from '../stores/modelCapabilitiesStore';
import { useChatStore } from '../stores/chatStore';
import { sessionToChatItem } from '../hooks/chatSessionMapping';
import { ChatArea } from '../components/chat/ChatArea';
import { ContentErrorBoundary, ImagePreview } from '../components/common';
import { PublicChatContext, type PublicChatInfo } from './PublicChatContext';
import { createPublicDraft, usePublicConversation } from './usePublicConversation';
import { Blank, ListSkeleton } from '../components/ui';
import { formatListTime } from '../utils/listTime';
import { t } from '../i18n';
import { readLocal, writeLocal } from '../storage';
import '../styles/standalone-chat.css';

const noExport = async () => {};
const noShare = async (): Promise<never> => { throw new Error('Unavailable'); };

function visitorSecret(token: string) {
  const key = `public-chat:visitor:${token}`;
  let value = readLocal(key);
  if (!value || !/^[A-Za-z0-9_-]{32,64}$/.test(value)) {
    value = Array.from(crypto.getRandomValues(new Uint8Array(24)), x => x.toString(16).padStart(2, '0')).join('');
    writeLocal(key, value);
  }
  return value;
}

function PublicEntry({ token, kind }: { token: string; kind: string }) {
  const [info, setInfo] = useState<PublicChatInfo | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      setPublicChatCredential({ token, visitor: visitorSecret(token) });
      const data = unwrapData<PublicChatInfo>(await apiRequest('/v1/public-chats/session'));
      if (cancelled) return;
      if (data.kind !== kind) throw new Error('kind');
      const st = useChatStore.getState();
      st.hydrateForUser(`public:${data.visitor_id}`);
      const chats = Object.fromEntries(data.chats.map(raw => {
        const chat = sessionToChatItem(raw);
        return [chat.id, { ...chat, projectName: data.kind === 'projects' ? data.name : undefined }];
      }));
      st.setStore({ chats, order: Object.keys(chats) });
      for (const id of Object.keys(chats)) st.addBackendSessionId(id);
      if (!useChatStore.getState().store.chats[useChatStore.getState().currentChatId]) createPublicDraft(data);
      await useModelCapabilitiesStore.getState().fetchCapabilities();
      if (cancelled) return;
      document.title = data.name;
      setInfo(data);
    })().catch(() => { if (!cancelled) setError(t('链接不可用')); });
    return () => { cancelled = true; };
  }, [token, kind, attempt]);
  if (error) return <div className="jx-publicState"><h1>{error}</h1><p>{t('链接可能已停用，请联系链接提供者')}</p>
    <Button onClick={() => { setInfo(null); setError(''); setAttempt(value => value + 1); }}>{t('重试')}</Button></div>;
  if (!info) return <div className="jx-publicState" aria-busy="true"><ListSkeleton rows={4} /></div>;
  return <PublicChatContext.Provider value={info}><PublicWorkspace key={info.visitor_id} info={info} /></PublicChatContext.Provider>;
}

function PublicWorkspace({ info }: { info: PublicChatInfo }) {
  const currentChatId = useChatStore(s => s.currentChatId);
  const setCurrentChatId = useChatStore(s => s.setCurrentChatId);
  const newChatAction = useChatStore(s => s.newChat);
  const order = useChatStore(s => s.store.order);
  const titles = useChatStore(useShallow(s => s.store.order.map(id => s.store.chats[id]?.title || '')));
  const times = useChatStore(useShallow(s => s.store.order.map(id => s.store.chats[id]?.updatedAt ?? 0)));
  const hasMessages = useChatStore(s => !!s.store.chats[s.currentChatId]?.messages.length);
  const conversation = usePublicConversation(info);
  const files = useComposerFiles(getApiUrl());
  const { inputRef, fileInputRef, chatListRef, messagesEndRef, handleContentRef, userScrolledUpRef } =
    useChatViewport(currentChatId, hasMessages, true);
  const send = (text?: string) => {
    userScrolledUpRef.current = false;
    conversation.send(text);
  };
  const newChat = () => { newChatAction(); createPublicDraft(info); };
  return <div className="jx-appShell jx-publicChat">
    <header>
      <strong title={info.name}>{info.name}</strong>
      <Dropdown trigger={['click']} placement="bottomRight" menu={{ selectedKeys: [currentChatId], className: 'jx-publicHistory', items: [
        ...order.map((id, index) => ({ key: id, label: <span className="jx-publicHistoryItem"><span>{titles[index] || t('新对话')}</span><small>{formatListTime(times[index] || null)}</small></span>, onClick: () => setCurrentChatId(id) })),
        ...(order.length ? [{ type: 'divider' as const }] : []), { key: 'note', disabled: true, label: t('仅保存在当前设备') },
      ] }}><Button type="text" icon={<Clock />} aria-label={t('历史对话')}><span>{t('历史对话')}</span></Button></Dropdown>
      <Button icon={<Plus />} aria-label={t('新对话')} onClick={newChat}><span>{t('新对话')}</span></Button>
    </header>
    <div className="jx-publicBody">
      <main className="jx-publicMain jx-primaryPane is-chatSurface"><div className="jx-publicContent jx-content--chatSurface">
        {conversation.error ? <div className="jx-publicState"><Blank inline error title={conversation.error} onRetry={conversation.retry} /></div>
          : conversation.loading ? <div className="jx-publicState"><ListSkeleton rows={4} /></div>
          : <ContentErrorBoundary fallback={<div className="jx-publicState"><Blank inline error title={t('加载失败')} /></div>}><ChatArea send={send} abort={conversation.abort}
              exportChatRecord={noExport} createChatShare={noShare} handleFileSelect={files.handleFileSelect} removeFile={files.removeFile}
              inputRef={inputRef} fileInputRef={fileInputRef} chatListRef={chatListRef} messagesEndRef={messagesEndRef} onViewportMount={handleContentRef} /></ContentErrorBoundary>}
      </div></main>
      <PublicFilePreview />
    </div>
    <ImagePreview />
  </div>;
}

export default function PublicChatApp() {
  const { resourceId = '', kind = '' } = useParams();
  return <PublicEntry key={`${kind}:${resourceId}`} token={resourceId} kind={kind} />;
}

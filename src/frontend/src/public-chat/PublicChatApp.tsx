import { FilePreviewPane } from '../components/file/FilePreviewPane';
import { useCanvasStore } from '../stores/canvasStore';
import { X } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import { useParams } from 'react-router';
import { useShallow } from 'zustand/react/shallow';
import { Button, Layout } from 'antd';
import { Menu, PanelLeft, Plus, SquarePen } from 'lucide-react';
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
import { AccountGate } from '../components/AccountGate';
import { PublicChatContext, type PublicChatInfo } from './PublicChatContext';
import { createPublicDraft, usePublicConversation } from './usePublicConversation';
import { Blank, IconButton, ListSkeleton } from '../components/ui';
import { RailButton, SidebarHeader } from '../components/sidebar/navigation';
import { AccountMenu } from '../components/sidebar/SidebarUtilities';
import { SettingsDialog } from '../components/settings/SettingsDialog';
import { useSettingsDialogStore } from '../stores/settingsDialogStore';
import { useIsMobileViewport } from '../hooks/useIsMobileViewport';
import { formatListTime } from '../utils/listTime';
import { t } from '../i18n';
import { readLocal, removeLocal } from '../storage';
import { useAuthStore } from '../stores/authStore';
import '../styles/standalone-chat.css';

const noExport = async () => {};
const noShare = async (): Promise<never> => { throw new Error('Unavailable'); };

/** Before links required sign-in, a random key in this browser stood for the visitor.
 *  Sent once after sign-in so the server moves those conversations onto the account. */
const browserKeyName = (token: string) => `public-chat:visitor:${token}`;
function browserKey(token: string) {
  const value = readLocal(browserKeyName(token));
  return value && /^[A-Za-z0-9_-]{32,64}$/.test(value) ? value : '';
}

/** Links belong to signed-in people: the same sign-in as the workspace (no session sends
 *  the browser to the sign-in page and back here). */
function PublicAuthGate({ children }: { children: ReactNode }) {
  useEffect(() => { void useAuthStore.getState().initAuth(); }, []);
  return <AccountGate>{children}</AccountGate>;
}

function PublicEntry({ token, kind }: { token: string; kind: string }) {
  const [info, setInfo] = useState<PublicChatInfo | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      setPublicChatCredential({ token });
      const legacy = browserKey(token);
      const data = unwrapData<PublicChatInfo>(await apiRequest('/v1/public-chats/session',
        legacy ? { headers: { 'X-Public-Legacy-Visitor': legacy } } : undefined));
      if (legacy) removeLocal(browserKeyName(token));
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
    })().catch((failure: Error) => {
      // Sign-in expired mid-way: the auth store takes over (sign-in page or expired dialog).
      if (!cancelled && failure.message !== 'Session expired') setError(t('链接不可用'));
    });
    return () => { cancelled = true; };
  }, [token, kind, attempt]);
  if (error) return <div className="jx-publicState"><h1>{error}</h1>
    <Button onClick={() => { setInfo(null); setError(''); setAttempt(value => value + 1); }}>{t('重试')}</Button></div>;
  if (!info) return <div className="jx-publicState" aria-busy="true"><ListSkeleton rows={4} /></div>;
  return <PublicChatContext.Provider value={info}><PublicWorkspace key={info.visitor_id} info={info} /></PublicChatContext.Provider>;
}

function PublicWorkspace({ info }: { info: PublicChatInfo }) {
  const currentChatId = useChatStore(s => s.currentChatId);
  const setCurrentChatId = useChatStore(s => s.setCurrentChatId);
  const newChatAction = useChatStore(s => s.newChat);
  const title = useChatStore(s => s.store.chats[s.currentChatId]?.title || '');
  const hasMessages = useChatStore(s => !!s.store.chats[s.currentChatId]?.messages.length);
  const conversation = usePublicConversation(info);
  const files = useComposerFiles(getApiUrl());
  const mobile = useIsMobileViewport();
  const [collapsed, setCollapsed] = useState(mobile);
  const { inputRef, fileInputRef, chatListRef, messagesEndRef, handleContentRef, userScrolledUpRef } =
    useChatViewport(currentChatId, hasMessages, true);
  const send = (text?: string) => {
    userScrolledUpRef.current = false;
    conversation.send(text);
  };
  const newChat = () => { newChatAction(); createPublicDraft(info); if (mobile) setCollapsed(true); };
  const select = (id: string) => { setCurrentChatId(id); if (mobile) setCollapsed(true); };
  const heading = hasMessages ? title || t('对话') : t('新对话');
  return <Layout className="jx-appShell jx-publicChat">
    <PublicSidebar info={info} mobile={mobile} collapsed={collapsed} onCollapse={setCollapsed} onNewChat={newChat} onSelect={select} />
    {mobile && !collapsed && <button type="button" className="jx-mobileSidebarBackdrop" aria-label={t('关闭侧边栏')} onClick={() => setCollapsed(true)} />}
    <Layout className="jx-appMainLayout">
      <div className="jx-primaryPane is-chatSurface">
        <header className="jx-mobileHeader">
          <IconButton className="jx-mobileMenuBtn" label={t('打开侧边栏')} icon={<Menu />} onClick={() => setCollapsed(false)} />
          <span className="jx-chatTopbarTitle">{heading}</span>
          <IconButton className="jx-mobileNewChatBtn" label={t('新建对话')} icon={<SquarePen />} onClick={newChat} />
        </header>
        <div className="jx-frameTop"><span className="jx-chatTopbarTitle" title={heading}>{heading}</span></div>
        <div className="jx-mainRow"><div className="jx-conversationColumn">
          <div className="jx-content jx-content--chatSurface jx-publicContent">
            {conversation.error ? <div className="jx-publicState"><Blank inline error title={conversation.error} onRetry={conversation.retry} /></div>
              : conversation.loading ? <div className="jx-publicState"><ListSkeleton rows={4} /></div>
              : <ContentErrorBoundary fallback={<div className="jx-publicState"><Blank inline error title={t('加载失败')} /></div>}><ChatArea send={send} abort={conversation.abort}
                  exportChatRecord={noExport} createChatShare={noShare} handleFileSelect={files.handleFileSelect} removeFile={files.removeFile}
                  inputRef={inputRef} fileInputRef={fileInputRef} chatListRef={chatListRef} messagesEndRef={messagesEndRef} onViewportMount={handleContentRef} /></ContentErrorBoundary>}
          </div>
          <PublicFilePreview />
        </div></div>
      </div>
    </Layout>
    <ImagePreview />
    <SettingsDialog />
  </Layout>;
}

/** The account menu's only page is settings: the same dialog as in the workspace. */
const openSettings = () => useSettingsDialogStore.getState().show();

/** 和主界面经典排布同一套侧栏：名称、新建对话、历史对话；收起后留一条图标栏。 */
function PublicSidebar({ info, mobile, collapsed, onCollapse, onNewChat, onSelect }: {
  info: PublicChatInfo; mobile: boolean; collapsed: boolean; onCollapse: (collapsed: boolean) => void; onNewChat: () => void; onSelect: (id: string) => void;
}) {
  const currentChatId = useChatStore(s => s.currentChatId);
  // Conversations that have started (an unsent draft is not history); each row reads its own title and time.
  const started = useChatStore(useShallow(s => s.store.order.filter(id => !!s.store.chats[id]?.messages.length || s.backendSessionIds.has(id))));
  return <Layout.Sider width={256} collapsedWidth={mobile ? 0 : 52} collapsed={collapsed} theme="light" className="jx-sider jx-classicShell">
    {collapsed ? <nav className="jx-moduleRail" aria-label={t('导航')}>
      <RailButton label={t('展开侧边栏')} icon={<PanelLeft />} onClick={() => onCollapse(false)} />
      <RailButton label={t('新建对话')} icon={<Plus />} onClick={onNewChat} />
      <div className="jx-sideFooter"><AccountMenu onSetPanel={openSettings} /></div>
    </nav> : <aside className="jx-moduleSidebar" aria-label={t('导航')}>
      <SidebarHeader search={false} onCollapse={() => onCollapse(true)} title={<strong title={info.name}>{info.name}</strong>} />
      <button type="button" className="jx-newChatBtn" onClick={onNewChat}><Plus aria-hidden="true" /><span>{t('新建对话')}</span></button>
      <div className="jx-sidebarScrollArea">
        <section className="jx-historyGroup" aria-label={t('历史对话')}>
          <div className="jx-historyGroupHeaderRow"><span>{t('历史对话')}</span></div>
          <div className="jx-historyGroupList">
            {started.map(id => <HistoryRow key={id} id={id} active={id === currentChatId} onSelect={onSelect} />)}
          </div>
        </section>
      </div>
      <div className="jx-sideFooter jx-sideFooter--row">
        <AccountMenu expanded onSetPanel={openSettings} />
      </div>
    </aside>}
  </Layout.Sider>;
}

function HistoryRow({ id, active, onSelect }: { id: string; active: boolean; onSelect: (id: string) => void }) {
  const title = useChatStore(s => s.store.chats[id]?.title || '');
  const time = useChatStore(s => s.store.chats[id]?.updatedAt ?? 0);
  return <button type="button" className={`jx-historyItem${active ? ' active' : ''}`} aria-current={active ? 'page' : undefined} onClick={() => onSelect(id)}>
    <span className="jx-historyTitle" title={title}>{title || t('对话')}</span>
    <span className="jx-historyEnd">{formatListTime(time || null)}</span>
  </button>;
}

export default function PublicChatApp() {
  const { resourceId = '', kind = '' } = useParams();
  return <PublicAuthGate><PublicEntry key={`${kind}:${resourceId}`} token={resourceId} kind={kind} /></PublicAuthGate>;
}

function PublicFilePreview() {
  const { isOpen, activeView, artifact, closeCanvas } = useCanvasStore(useShallow(s => ({ isOpen: s.isOpen, activeView: s.activeView, artifact: s.artifact, closeCanvas: s.closeCanvas })));
  if (!isOpen || activeView !== 'file' || !artifact) return null;
  return <aside className="jx-publicFile" aria-label={artifact.name}>
    <header><span title={artifact.name}>{artifact.name}</span><IconButton label={t('关闭')} icon={<X />} onClick={closeCanvas} /></header>
    <FilePreviewPane item={{
      id: artifact.file_id, file_id: artifact.file_id, name: artifact.name,
      type: artifact.mime_type?.startsWith('image/') ? 'image' : 'document',
      download_url: artifact.url, mime_type: artifact.mime_type, size: artifact.size,
      chat_id: artifact.chat_id, origin: artifact.origin, created_at: '',
    }} />
  </aside>;
}

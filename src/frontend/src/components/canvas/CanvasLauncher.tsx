import { useCanvasPane, useCanvasPaneId } from './useCanvasPane';
import { useEffect, useRef, useState } from 'react';
import { Button, Input } from 'antd';
import { ArrowRight, Globe, LoaderCircle, MessageSquare, Paperclip, Zap } from 'lucide-react';
import { apiRequest, unwrapData, uploadFile } from '../../api';
import type { ModuleContribution } from '../../plugin-ui/types';
import type { ResourceBinding } from '../../plugin-ui/module/resource';
import { t } from '../../i18n';
import { resolveText } from '../../plugin-ui/i18n';
import { useCanvasStore } from '../../stores/canvasStore';
import { usePluginUiStore } from '../../stores/pluginUiStore';
import { useChatStore } from '../../stores/chatStore';
import { useCatalogStore } from '../../stores/catalogStore';
import { composerActions, useComposerStore } from '../../stores/composerStore';
import { useSpaceCanvas } from '../myspace/useSpaceCanvas';
import { searchSpaceFiles } from '../myspace/spaceFilesApi';
import { FileGlyph, IconButton, List, Row } from '../ui';
import type { ResourceItem } from '../../types';
import { CanvasFrame } from './CanvasFrame';
import { tabTitle, tabIcon, tabKindLabel } from './canvasTabPresentation';
import { useCanvasLauncherStore } from './canvasLauncherStore';
import { useCanvasGuard } from './useCanvasGuard';
import { useCanvasChatId } from './selection/canvasChat';
import { useSideChatStore } from '../../stores/sideChatStore';
import { isSideChat } from '../../utils/sideChat';
import './CanvasLauncher.css';

export function CanvasLauncher() {
  const [query, setQuery] = useState('');
  const [found, setFound] = useState<ResourceItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const fileInput = useRef<HTMLInputElement>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const pane = useCanvasPaneId();
  const paneState = useCanvasPane();
  const tabs = paneState.tabs;
  const activeTabId = paneState.activeTabId;
  const items = usePluginUiStore(s => s.items);
  const navigateBound = useCanvasLauncherStore(s => activeTabId ? s.navigations[activeTabId] : undefined);
  const dismiss = useCanvasLauncherStore(s => s.dismiss);
  const guard = useCanvasGuard();
  // A blank side chat belongs to the conversation this canvas sits beside, once that
  // conversation is on the server and has a finished answer to anchor to.
  const parentChatId = useCanvasChatId();
  const sideChatReady = useChatStore(s => !!parentChatId && !isSideChat(parentChatId)
    && s.backendSessionIds.has(parentChatId)
    && !!s.store.chats[parentChatId]?.messages.some(m => m.role === 'assistant' && !m.isStreaming));
  const sideChatOpening = useSideChatStore(s => !!parentChatId && !!s.opening[parentChatId]);
  useEffect(() => {
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) dismiss();
    };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [busy, dismiss]);
  const modules = items.flatMap(item => (item.contributes.modules || [])
    .filter(module => module.surface === 'canvas' && !!module.resource_binding)
    .map(module => ({ slug: item.slug, module })));
  const browser = modules.find(({ module }) => module.canvas_header === 'module') ?? modules[0];
  const keyword = query.trim();
  useEffect(() => {
    if (!keyword) { setFound([]); return undefined; }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchSpaceFiles(keyword, 8, controller.signal).then(setFound)
        .catch(() => { if (!controller.signal.aborted) setFound([]); });
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [keyword]);
  const activate = (id: string) => {
    if (id === activeTabId) { dismiss(); return; }
    guard(() => { dismiss(); useCanvasStore.getState().activateTab(id, pane); });
  };
  const openSideChat = () => {
    if (!parentChatId || !sideChatReady) return;
    guard(() => {
      dismiss();
      void useSideChatStore.getState().open(parentChatId, undefined, null);
    });
  };
  const openPanel = (panel: 'chat') => guard(() => {
    dismiss();
    useCanvasStore.getState().closeCanvas();
    useCatalogStore.getState().setPanel(panel);
  }, 'all');
  const openFile = async (file: File) => {
    setBusy(true); setError('');
    const { currentChatId, currentUserId } = useChatStore.getState();
    try {
      const uploaded = await uploadFile(file, currentChatId || undefined);
      const current = useChatStore.getState();
      if (!mounted.current || current.currentUserId !== currentUserId || current.currentChatId !== currentChatId) return;
      dismiss();
      useCanvasStore.getState().focusPane(pane);
      useCanvasStore.getState().openCanvas({
        file_id: uploaded.file_id, name: uploaded.name || file.name,
        url: uploaded.download_url, mime_type: uploaded.mime_type, size: uploaded.size,
        origin: uploaded.origin, chat_id: currentChatId || undefined,
      });
    } catch (cause) { if (mounted.current) setError(cause instanceof Error ? cause.message : t('上传失败')); }
    finally { if (mounted.current) setBusy(false); }
  };
  /** The browser tab's own navigation when it is the one behind this page, otherwise a new browser. */
  const navigate = async () => {
    if (!keyword || busy || !browser) return;
    if (!navigateBound) { void openModule(browser.slug, browser.module, keyword); return; }
    setBusy(true); setError('');
    try {
      await navigateBound(keyword);
      if (mounted.current) dismiss();
    } catch (cause) { if (mounted.current) setError(cause instanceof Error ? cause.message : t('打开失败')); }
    finally { if (mounted.current) setBusy(false); }
  };
  const openInCanvas = useSpaceCanvas();
  const openSpaceFile = (item: ResourceItem) => {
    useCanvasStore.getState().focusPane(pane);
    openInCanvas(item);
  };
  const openModule = async (slug: string, module: ModuleContribution, address?: string) => {
    const canvas = paneState;
    const chat = useChatStore.getState();
    const chatId = canvas.pluginTarget?.chatId || canvas.artifact?.chat_id || chat.currentChatId;
    const existing = tabs.find(tab => tab.kind === 'plugin' && tab.target.slug === slug
      && tab.target.canvasId === module.id && tab.target.status === 'success'
      && tab.target.resource?.status !== 'closed' && (!chatId || tab.target.chatId === chatId));
    if (existing && !address) { activate(existing.id); return; }
    if (!chatId) { setError(t('请先打开对话')); return; }
    guard(() => {
      setBusy(true); setError('');
      const target = chat.store.chats[chatId]?.runTarget;
      void apiRequest('/v1/plugins/' + encodeURIComponent(slug) + '/resources/' + encodeURIComponent(module.id),
        { method: 'POST', body: JSON.stringify({ chat_id: chatId }) }, target || undefined)
        .then(response => {
          const current = useChatStore.getState();
          if (!mounted.current || current.currentUserId !== chat.currentUserId || current.currentChatId !== chat.currentChatId) return;
          const output = unwrapData<{ resource: ResourceBinding }>(response);
          dismiss();
          useCanvasStore.getState().focusPane(pane);
          useCanvasStore.getState().openPluginView({
            slug, canvasId: module.id, chatId, title: resolveText(module.title),
            status: 'success', output,
          });
          if (address) openAddressWhenReady(address);
        }).catch(cause => { if (mounted.current) setError(cause instanceof Error ? cause.message : t('打开失败')); })
        .finally(() => { if (mounted.current) setBusy(false); });
    });
  };
  const shortcuts = items.flatMap(item => (item.contributes.shortcuts || [])
    .filter(entry => !!entry.prompt).map(entry => ({ ...entry, key: item.slug + ':' + entry.id })));
  const matchedTabs = tabs.filter(tab => tabTitle(tab).toLowerCase().includes(keyword.toLowerCase()));
  const runShortcut = (prompt: string) => guard(() => {
    const store = useComposerStore.getState();
    const owner = store.scopes[store.activeKey];
    if (!owner) { setError(t('请先打开对话')); return; }
    composerActions(owner).setInput(prompt);
    dismiss(); useCanvasStore.getState().closeCanvas(); useCatalogStore.getState().setPanel('chat');
  }, 'all');

  return <CanvasFrame label={t('新标签页')} className="jx-canvasLauncher">
    <div className="jx-canvas-body"><div className="jx-canvasLauncher-content">
      <Input autoFocus className="jx-canvasLauncher-search" value={query} disabled={busy} onChange={event => setQuery(event.target.value)}
        placeholder={browser ? t('搜索文件或输入网址') : t('搜索文件')} aria-label={browser ? t('搜索文件或输入网址') : t('搜索文件')}
        onPressEnter={() => { if (browser) void navigate(); else if (found[0]) openSpaceFile(found[0]); }}
        suffix={browser ? <IconButton label={t('打开网页')} icon={<ArrowRight />} disabled={busy || !keyword} onClick={() => void navigate()} /> : <span />} />
      <div className="jx-canvasLauncher-tools">
        <Button size="small" disabled={busy} icon={busy ? <LoaderCircle className="jx-viewerState-spin" /> : <Paperclip />}
          onClick={() => guard(() => fileInput.current?.click())}>{busy ? t('正在处理') : error ? t('重新选择文件') : t('上传文件')}</Button>
        {modules.map(({ slug, module }) => <Button key={slug + ':' + module.id} size="small" disabled={busy} icon={<Globe />}
          onClick={() => void openModule(slug, module)}>{resolveText(module.title)}</Button>)}
        <Button size="small" disabled={busy || !sideChatReady || sideChatOpening} icon={<MessageSquare />} onClick={openSideChat}
          title={sideChatReady ? undefined : t('对话有回答后可用')}>{t('侧边对话')}</Button>
        {shortcuts.map(entry => <Button key={entry.key} size="small" disabled={busy} icon={<Zap />}
          onClick={() => runShortcut(resolveText(entry.prompt))}>{resolveText(entry.label)}</Button>)}
        <Button size="small" type="text" disabled={busy} onClick={() => openPanel('chat')}>{t('返回对话')}</Button>
      </div>
      {error && <p className="jx-canvasLauncher-error" role="alert">{error}</p>}
      <List>
        {matchedTabs.map(tab => <Row key={tab.id} icon={tabIcon(tab)} title={tabTitle(tab)} end={tabKindLabel(tab)} onClick={() => activate(tab.id)} />)}
        {found.filter(item => !tabs.some(tab => tab.kind === 'file' && tab.artifact.file_id === item.file_id))
          .map(item => <Row key={item.id} icon={<FileGlyph name={item.name} />} title={item.name} end={t('我的空间')} onClick={() => openSpaceFile(item)} />)}
      </List>
      <input ref={fileInput} type="file" hidden onChange={event => {
        const file = event.target.files?.[0]; event.target.value = '';
        if (file) void openFile(file);
      }} />
    </div></div>
  </CanvasFrame>;
}

/** A new browser registers its navigation once it is connected. */
function openAddressWhenReady(address: string) {
  const tabId = useCanvasStore.getState().activeTabId;
  if (!tabId) return;
  const stop = useCanvasLauncherStore.subscribe(({ navigations }) => {
    const navigate = navigations[tabId];
    if (!navigate) return;
    stop();
    void navigate(address);
  });
  setTimeout(stop, 60_000);
}

import { Bot, Globe, LayoutGrid, MessageSquare, Network, ShieldCheck } from 'lucide-react';
import { useChatStore } from '../../stores/chatStore';
import { t } from '../../i18n';
import { usePluginUiStore } from '../../stores/pluginUiStore';
import type { CanvasTab } from '../../stores/canvasStore';
import { getFilePreviewKind } from '../../utils/filePreviewKind';
import { FileGlyph } from '../ui';
import { canvasRenderer } from './customCanvasRegistry';

/** Full name, as announced and shown on hover. */
export function tabTitle(tab: CanvasTab): string {
  if (tab.kind === 'file') return tab.artifact.name;
  if (tab.kind === 'subagent') return tab.target.agent.name;
  if (tab.kind === 'plugin') return tab.target.title || t('插件视图');
  if (tab.kind === 'custom') return tab.target.title;
  if (tab.kind === 'sideChat') return useChatStore.getState().store.chats[tab.target.chatId]?.title || t('侧边对话');
  return t('校验');
}

/** The icon already tells documents apart, so only code keeps its extension on the tab. */
export function tabLabel(tab: CanvasTab): string {
  const title = tabTitle(tab);
  if (tab.kind !== 'file' || ['text', 'json', 'unknown'].includes(getFilePreviewKind(tab.artifact))) return title;
  return title.replace(/(.)\.[a-z0-9]{1,8}$/i, '$1');
}

/** What kind of tab this is, when its icon alone is not enough (tab menu, new-tab page). */
export function tabKindLabel(tab: CanvasTab): string {
  if (tab.kind === 'file') return tab.dirty ? t('未保存') : '';
  if (tab.kind === 'subagent') return t('子智能体');
  if (tab.kind === 'sideChat') return t('侧边对话');
  return '';
}

export function tabIcon(tab: CanvasTab) {
  if (tab.kind === 'file') return <FileGlyph name={tab.artifact.name} />;
  if (tab.kind === 'subagent') return <Bot />;
  if (tab.kind === 'sideChat') return <MessageSquare />;
  if (tab.kind === 'custom') return canvasRenderer(tab.target.renderer)?.icon?.() ?? <LayoutGrid />;
  if (tab.kind === 'plugin') {
    const module = usePluginUiStore.getState().findModule(tab.target.slug, tab.target.canvasId)?.contribution;
    return module?.resource_binding ? <Globe /> : <Network />;
  }
  return <ShieldCheck />;
}

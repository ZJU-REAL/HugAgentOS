import { useEffect, useMemo, useState } from 'react';
import { listReferencableChats } from '../../api';
import type { ReferencableChat } from '../../types';
import { useAgentMention, type MentionAction } from './useAgentMention';
import type { ComposerOptions, SlashEntry } from './composerTypes';
import { t } from '../../i18n';
import type { ComposerState } from './useComposerState';
import { PROJECT_INIT_COMMAND_ID, PROJECT_INIT_COMMAND_MESSAGE } from '../../constants/chat';

export function useComposerSuggestions(state: ComposerState, { disableMention }: ComposerOptions) {
  const {
    input, installedPlugins, skills, canInitProject, referencedChats,
    activeLocalMode, planModeAllowed, planMode, workflowModeOn, showLoopEntry, loopMode, chatSummary, currentChatId, compact,
  } = state;
  const [referencableChats, setReferencableChats] = useState<ReferencableChat[]>([]);

  const slashEntries = useMemo<SlashEntry[]>(() => {
    const q = input.startsWith('/') ? input.slice(1).toLowerCase() : '';
    const qt = q.trim();
    const matchText = (...fields: string[]) => !q || fields.some((f) => f.toLowerCase().includes(q));
    const matchAlias = (...aliases: string[]) => aliases.some((a) => a.includes(qt));
    const pluginEntries: SlashEntry[] = installedPlugins
      .filter((p) => p.callable !== false && matchText(p.name, p.description))
      .map((p) => ({ kind: 'plugin', id: p.install_id, name: p.name, description: p.description.trim(), extra: p.enabled === false ? t('未启用') : undefined, plugin: p }));
    const skillEntries: SlashEntry[] = (skills || [])
      .filter((s) => matchText(s.name, s.desc))
      .map((s) => ({ kind: 'skill', id: s.id, name: s.name, description: s.desc.trim(), extra: s.enabled ? undefined : t('未启用') }));
    const operations: SlashEntry[] = [
      ...(currentChatId && !compact && matchAlias('fork', '创建分支') ? [{ kind: 'chat_action' as const, action: 'fork' as const, id: 'fork', name: t('创建分支'), extra: '/fork' }] : []),
      ...(matchAlias('compact', '压缩上下文') ? [{ kind: 'command' as const, id: 'context-compact', name: t('压缩上下文'), extra: '/compact', command: { id: 'context-compact', label: t('压缩上下文'), message: '/compact' } }] : []),
      ...(canInitProject && matchAlias('init', '写项目说明', '初始化指令', 'agents.md') ? [{ kind: 'command' as const, id: PROJECT_INIT_COMMAND_ID, name: t('写项目说明'), extra: PROJECT_INIT_COMMAND_MESSAGE, command: { id: PROJECT_INIT_COMMAND_ID, label: t('写项目说明'), message: PROJECT_INIT_COMMAND_MESSAGE } }] : []),
    ];
    const referenced = new Set(referencedChats.map((c) => c.chat_id));
    const chatEntries: SlashEntry[] = referencableChats
      .filter((c) => !referenced.has(c.chat_id))
      .map((c) => ({ kind: 'chat', id: c.chat_id, name: c.title, extra: c.last_active_display, chat: c }));
    return [...operations, ...skillEntries, ...pluginEntries, ...chatEntries];
  }, [input, installedPlugins, skills, canInitProject, referencableChats, referencedChats, currentChatId, compact]);

  const mentionActions = useMemo<MentionAction[]>(() => [
    { id: 'files', name: activeLocalMode ? t('本机文件') : t('全部文件') },
    ...(planModeAllowed ? [{ id: 'plan' as const, name: t('计划模式'), active: planMode }] : []),
    ...(!compact ? [{ id: 'workflow' as const, name: t('工作流模式'), active: workflowModeOn }] : []),
    ...(showLoopEntry ? [{ id: 'loop' as const, name: t('自主循环'), active: loopMode }] : []),
  ], [activeLocalMode, planModeAllowed, planMode, workflowModeOn, showLoopEntry, loopMode, compact]);

  const {
    mentionVisible, setMentionVisible, mentionQuery, selectedIndex: mIdx, setSelectedIndex: setMIdx,
    handleInputChange: mentionInputChange, handleKeyDown: mentionKeyDown, candidates: mentionCandidates,
  } = useAgentMention(input, mentionActions, { agentsAllowed: !disableMention, filesAllowed: !activeLocalMode });
  const [slashVisible, setSlashVisible] = useState(false);
  const [sIdx, setSIdx] = useState(0);

  const slashInputChange = (value: string, prevValue: string) => {
    const v = value.trimEnd(), p = prevValue.trimEnd();
    if (p === '' && /^\/[^\s]*$/.test(v)) { setSlashVisible(true); setSIdx(0); return; }
    if (slashVisible) { if (v.startsWith('/') && !v.slice(1).includes(' ')) setSIdx(0); else setSlashVisible(false); }
  };

  const slashKeyDown = (e: React.KeyboardEvent, itemCount: number): boolean => {
    if (!slashVisible) return false;
    if (e.key === 'ArrowDown') { e.preventDefault(); setSIdx((i) => Math.min(i + 1, Math.max(0, itemCount - 1))); return true; }
    if (e.key === 'ArrowUp') { e.preventDefault(); setSIdx((i) => Math.max(i - 1, 0)); return true; }
    if (e.key === 'Escape') { e.preventDefault(); setSlashVisible(false); return true; }
    return false;
  };

  useEffect(() => {
    if (!slashVisible) return;
    const query = input.startsWith('/') ? input.slice(1).trim() : '';
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void listReferencableChats({ q: query, projectId: chatSummary?.projectId, excludeChatId: currentChatId })
        .then((items) => { if (!cancelled) setReferencableChats(items); }, () => { if (!cancelled) setReferencableChats([]); });
    }, query ? 200 : 0);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [slashVisible, input, chatSummary?.projectId, currentChatId]);

  return {
    slashEntries, mentionVisible, setMentionVisible, mIdx, setMIdx,
    mentionInputChange, mentionKeyDown, mentionQuery, mentionCandidates,
    slashVisible, setSlashVisible, sIdx, setSIdx, slashInputChange, slashKeyDown,
  };
}

export type ComposerSuggestions = ReturnType<typeof useComposerSuggestions>;

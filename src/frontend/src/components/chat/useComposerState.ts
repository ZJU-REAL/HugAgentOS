import { chatDraftKey, useComposerDraft, useComposerStore } from '../../stores/composerStore';
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { message } from 'antd';
import { useChatStore, useCatalogStore, useAuthStore, usePluginStore, usePluginUiStore, useEditionStore } from '../../stores';
import { useProjectStore } from '../../stores/projectStore';
import { projectOverviewId } from '../../stores/chatStore';
import { projectCreationTargets, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useAgentStore } from '../../stores/agentStore';
import { useModelCapabilitiesStore } from '../../stores/modelCapabilitiesStore';
import { createLocalProject, getProject } from '../../api';
import type { ProjectDetail } from '../../types';
import { resolveWorkflowModeActive } from '../../utils/chatMode';
import { canInitializeProject } from '../../utils/projectCommands';
import type { ComposerOptions } from './composerTypes';
import { t } from '../../i18n';
import { isImeKey } from '../../utils/ime';
import { DESKTOP_LOCAL_FOLDER_EVENT } from '../../constants/events';

export function useComposerState({
  abort, chatId, compact = false,
}: ComposerOptions) {
  // Narrow selectors: a whole-store subscription re-rendered the composer on every
  // streaming commit of any chat.
  const {
    planMode: currentPlanMode, loopMode: currentLoopMode, setLoopMode, enterChatMode, exitChatMode,
    moveChatToProject, unbindChatProject, updateQueuedMessage,
  } = useChatStore(useShallow((s) => ({
    planMode: s.planMode, loopMode: s.loopMode, setLoopMode: s.setLoopMode,
    enterChatMode: s.enterChatMode, exitChatMode: s.exitChatMode,
    moveChatToProject: s.moveChatToProject, unbindChatProject: s.unbindChatProject,
    updateQueuedMessage: s.updateQueuedMessage,
  })));
  const queuedMessage = useChatStore((s) => s.queuedMessages[chatId]);
  const activeRunId = useChatStore((s) => s.activeRuns[chatId]?.runId);
  // The composer edits the conversation it is mounted in, not necessarily the current chat.
  const currentChatId = chatId;
  const isCurrentChat = useChatStore((s) => s.currentChatId === chatId);
  const sending = useChatStore((s) => s.sendingChatIds.has(chatId));
  // Only the chat fields the composer shows: the whole record changes on every
  // streaming commit and re-rendered the composer with it.
  const chatSummary = useChatStore(useShallow((s) => {
    const chat = s.store.chats[chatId];
    if (!chat) return null;
    return {
      projectId: chat.projectId,
      projectName: chat.projectName,
      agentId: chat.agentId,
      agentName: chat.agentName,
      siteChat: !!chat.siteChat,
      workflowModeActive: resolveWorkflowModeActive(chat),
      messageCount: chat.messages.length,
      projectOverviewId: projectOverviewId(chat),
    };
  }));
  const suggestedFollowUp = useSuggestedFollowUp(chatId);
  // Plan / loop / workflow are modes of the main conversation; a compact (side) composer is plain chat.
  const planMode = !compact && isCurrentChat && currentPlanMode;
  const loopMode = !compact && isCurrentChat && currentLoopMode;
  const loopCapEnabled = useAuthStore((s) => s.authUser?.can_run_autonomous_loop);
  // Loop capability and lab permission: undefined defaults to enabled.
  const labEnabled = useAuthStore((s) => s.authUser?.lab_enabled);
  // Which apps are open to the current user (same allowed_apps gate as the "App Center")
  const allowedApps = useAuthStore((s) => s.authUser?.allowed_apps ?? null);
  const isAppAllowed = (id: string) => !Array.isArray(allowedApps) || allowedApps.includes(id);
  const planModeAllowed = !compact && isAppAllowed('plan_mode');
  const skills = useCatalogStore((s) => s.catalog.skills);
  // Enabled MCP servers are user-facing "connectors" in the composer.
  const connectors = useCatalogStore((s) => s.catalog.mcp);
  const projects = useProjectStore((s) => s.list);
  const fetchProjects = useProjectStore((s) => s.fetchProjects);
  const setProjectCreateModalOpen = useProjectStore((s) => s.setCreateModalOpen);
  const agents = useAgentStore((s) => s.agents);
  const fetchAgents = useAgentStore((s) => s.fetchAgents);
  // The shared store: the capability center refreshes it after install/uninstall.
  const installedPlugins = usePluginStore((s) => s.installed);
  useEffect(() => {
    void usePluginStore.getState().fetchInstalled();
    // 插件贡献的工具卡片/画布声明也在这里首次拉取：对话面板是它们的主要出场位置。
    void usePluginUiStore.getState().fetchContributions();
  }, []);
  const draftKey = chatDraftKey(currentChatId);
  const visibleKey = useComposerStore(s => s.activeKey);
  const hasScope = useComposerStore(s => !!s.scopes[draftKey]);
  useLayoutEffect(() => {
    // Only the main composer is "the" active draft (file drops, app actions target it); a
    // compact composer just makes sure its own draft scope exists.
    if (compact) { if (!hasScope) useComposerStore.getState().ensure(draftKey); return; }
    if (visibleKey !== draftKey) useComposerStore.getState().activate(draftKey);
  }, [compact, draftKey, visibleKey, hasScope]);
  const {
    input, setInput, quotedFollowUp, setQuotedFollowUp,
    activeSkill, setActiveSkill, activePlugin, setActivePlugin,
    activeConnector, setActiveConnector, activeMention, setActiveMention,
    activeCommand, setActiveCommand, referencedChats, addReferencedChat,
    removeReferencedChat, uploadedFiles, uploadingFiles, importedSpaceFiles,
  } = useComposerDraft(draftKey);
  const isCE = useEditionStore((s) => s.edition === 'ce');
  const workflowModeOn = !compact && !!chatSummary?.workflowModeActive;
  const showLoopEntry =
    !compact && !planMode && loopCapEnabled !== false && labEnabled !== false;
  // 当前部署能否读图：主模型原生多模态，或后台配了「图像理解（视觉桥）」角色。
  // 未加载完成时按 true 处理，避免首屏闪出一句「不识图」又立刻收回。
  const canReadImage = useModelCapabilitiesStore(
    (s) => !s.loaded || s.capabilities.can_read_image !== false,
  );
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const [mySpaceImportOpen, setMySpaceImportOpen] = useState(false);
  const [projectOpen, setProjectOpen] = useState(false);
  const [attachOpen, setAttachOpen] = useState(false);
  // Module C: no My Space in local mode → hide "从我的空间导入".
  const activeLocalMode = useDeploymentModeStore((s) => s.activeLocal);
  const provisionMode = useDeploymentModeStore((s) => s.provisionMode);
  const isDesktopShell = useDeploymentModeStore((s) => s.isDesktop);
  const {
    cloud: canCreateCloudProject,
    local: canCreateLocalProject,
  } = projectCreationTargets(isDesktopShell, provisionMode);
  // 项目下拉里的「新建本地项目」：跳壳的文件夹选择器（/__desktop/pick-local-folder），
  // 壳选完把路径以 hugagent:local-folder 事件回抛到页面；这里建项目、刷新列表并绑定当前会话。
  useEffect(() => {
    if (compact || !isDesktopShell || !canCreateLocalProject) return;
    const onFolder = (e: Event) => {
      const path = (e as CustomEvent<string>).detail;
      if (!path) return;
      const name = path.split(/[/\\]/).filter(Boolean).pop() || t('本地项目');
      createLocalProject({ name, local_path: path })
        .then((proj) => {
          void useProjectStore.getState().fetchProjects();
          const { currentChatId: chatId, moveChatToProject: move } = useChatStore.getState();
          if (chatId) void move(chatId, { projectId: proj.project_id, projectName: proj.name });
        })
        .catch((err) => {
          message.error(t('新建本地项目失败：{msg}', { msg: err?.message || String(err) }));
        });
    };
    window.addEventListener(DESKTOP_LOCAL_FOLDER_EVENT, onFolder as EventListener);
    return () => window.removeEventListener(DESKTOP_LOCAL_FOLDER_EVENT, onFolder as EventListener);
  }, [compact, isDesktopShell, canCreateLocalProject]);

  const commandProjectId = chatSummary?.projectId;
  const [loadedCommandProject, setLoadedCommandProject] = useState<ProjectDetail | null>(null);
  const listedCommandProject = projects.find((p) => p.project_id === commandProjectId);
  // Existing chats can refer to projects outside the paginated selector list.
  useEffect(() => {
    if (!commandProjectId || listedCommandProject) return;
    let cancelled = false;
    void getProject(commandProjectId).then((project) => {
      if (!cancelled) setLoadedCommandProject(project);
    }).catch(() => { if (!cancelled) setLoadedCommandProject(null); });
    return () => { cancelled = true; };
  }, [commandProjectId, listedCommandProject]);
  const commandProject = listedCommandProject
    ?? (loadedCommandProject?.project_id === commandProjectId ? loadedCommandProject : null);
  const canInitProject = canInitializeProject({
    projectId: commandProjectId,
    permission: commandProject?.permission,
    busy: sending,
    hasCapability: !!(activeSkill || activePlugin || activeConnector || activeMention
      || chatSummary?.agentId),
    specialMode: !!(planMode || workflowModeOn || loopMode),
  }) && !compact;

  const boundProjectId = chatSummary?.projectId;
  const boundProjectName =
    chatSummary?.projectName ||
    projects.find((p) => p.project_id === boundProjectId)?.name ||
    '';

  function onPickProject(projectId: string, projectName: string) {
    void moveChatToProject(currentChatId, { projectId, projectName });
  }

  function onEnterMode(mode: 'plan' | 'workflow') {
    enterChatMode(mode, { inPlace: true });
  }

  function onCloseMode(mode: 'plan' | 'workflow') {
    // 光翻标志位后端的计划和 run 会继续跑；abort() 会取消 run、取消计划、并把卡片落成已中断。
    if (mode === 'plan' && sending) {
      abort?.();
    }
    exitChatMode(mode);
  }


  return {
    compact, draftKey,
    input, setInput, quotedFollowUp, setQuotedFollowUp, activeSkill, setActiveSkill,
    activePlugin, setActivePlugin, activeConnector, setActiveConnector, activeMention,
    setActiveMention, activeCommand, setActiveCommand, planMode, loopMode, setLoopMode,
    currentChatId, unbindChatProject, queuedMessage, updateQueuedMessage,
    activeRunId, referencedChats, addReferencedChat, removeReferencedChat,
    isAppAllowed, planModeAllowed, skills, connectors, projects,
    fetchProjects, setProjectCreateModalOpen, agents, fetchAgents, installedPlugins,
    sending, uploadedFiles, uploadingFiles, importedSpaceFiles,
    isCE, chatSummary, workflowModeOn, showLoopEntry, canReadImage,
    imageInputRef, mySpaceImportOpen, setMySpaceImportOpen, projectOpen, setProjectOpen,
    attachOpen, setAttachOpen, activeLocalMode, isDesktopShell, canCreateCloudProject,
    canCreateLocalProject, canInitProject, boundProjectId, boundProjectName,
    onPickProject, onEnterMode, onCloseMode, suggestedFollowUp,
  };
}

export type ComposerState = ReturnType<typeof useComposerState>;

/** The latest finished answer's top follow-up question, offered as ghost text in an empty composer. */
export function useSuggestedFollowUp(chatId: string) {
  return useChatStore((s) => {
    const messages = s.store.chats[chatId]?.messages;
    const last = messages?.[messages.length - 1];
    if (!last || last.role !== 'assistant' || last.isStreaming) return null;
    return last.followUpQuestions?.find((q) => q.trim())?.trim() ?? null;
  });
}

/** What a key press does to the follow-up ghost text: Enter sends it, Tab fills the box with it. */
export function followUpKeyAction(event: KeyboardEvent, hint: string | null): 'send' | 'fill' | null {
  if (!hint || isImeKey(event) || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return null;
  return event.key === 'Enter' ? 'send' : event.key === 'Tab' ? 'fill' : null;
}

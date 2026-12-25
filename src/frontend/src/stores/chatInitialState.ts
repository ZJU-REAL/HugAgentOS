import type { ChatState } from './chatState';

/** Transient per-session state shared by initial load, user hydration, and logout reset. */
export const createChatSessionResetState = () => ({
  projectOverviewChatId: null as string | null,
  sendingChatIds: new Set<string>(),
  remoteRunningChatIds: new Set<string>(),
  backendSessionIds: new Set<string>(),
  loadedMsgIds: new Set<string>(),
  recentLoadedChats: [] as string[],
  messagePaging: {} as ChatState['messagePaging'],
  shareSelectionMode: false,
  selectedShareMessageUids: new Set<string>(),
  loopMode: false,
  currentPlanId: null as string | null,
  editingMessageUid: null as string | null,
  activeRuns: {} as ChatState['activeRuns'],
  compactionNotices: {} as ChatState['compactionNotices'],
  contextCompactions: {} as ChatState['contextCompactions'],
  contextUsages: {} as ChatState['contextUsages'],
});

export const createChatInitialState = () => ({
  ...createChatSessionResetState(),
  // currentUserId stays null until hydrateForUser runs after login. While null,
  // the store is empty and all save helpers no-op — avoids writing under another user's key.
  currentUserId: null as string | null,
  store: { chats: {}, order: [] } as ChatState['store'],
  storeRef: { chats: {}, order: [] } as ChatState['storeRef'],
  // No chat until hydrateForUser picks one: an id minted here belongs to no user.
  currentChatId: '',
  homeDraftId: null as string | null,
  sending: false,
  expandedThinking: new Set<string>(),
  chatMode: 'fast' as ChatState['chatMode'],
  lastStandardMode: 'fast' as ChatState['lastStandardMode'],
  modeSlug: 'standard',
  toolResultPanel: null as ChatState['toolResultPanel'],
  copiedMsg: null as ChatState['copiedMsg'],
  chatsLoading: false,
  toolDisplayNames: {} as ChatState['toolDisplayNames'],
  pendingScrollMessageTs: null as number | null,
  planMode: false,
  sessionLoadEpoch: 0,
  queuedMessages: {} as ChatState['queuedMessages'],
  visionReading: {} as ChatState['visionReading'],
  contextUsageEpochs: {} as ChatState['contextUsageEpochs'],
  planProgress: {} as ChatState['planProgress'],
});

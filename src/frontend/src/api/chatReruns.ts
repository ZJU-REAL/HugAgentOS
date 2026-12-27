import { authFetch, chatTargetHeaders, getApiUrl } from '../api';
import { useChatStore, useModelCapabilitiesStore } from '../stores';
import { useChatModeStore } from '../stores/chatModeStore';

/** Reruns use the same current model and locked mode effort as a normal send. */
export function requestChatRerun(
  chatId: string,
  target: { index: number; messageId?: string },
  signal: AbortSignal,
  newContent?: string,
): Promise<Response> {
  const state = useChatStore.getState();
  // Same rule as a send: the global pickers belong to the chat on screen; any other chat
  // (a side chat beside it) reruns with what its own record says.
  const isCurrent = chatId === state.currentChatId;
  const record = state.store.chats[chatId];
  const chatMode = isCurrent ? state.chatMode : record?.thinkingEffort ?? state.chatMode;
  const caps = useModelCapabilitiesStore.getState();
  const modeStore = useChatModeStore.getState();
  const modeSlug = modeStore.effectiveSlug(isCurrent ? state.modeSlug : record?.modeSlug ?? 'standard');
  const mode = modeStore.modeOf(modeSlug);
  return authFetch(`${getApiUrl()}/v1/chats/${encodeURIComponent(chatId)}/${newContent === undefined ? 'regenerate' : 'edit'}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...chatTargetHeaders(chatId) },
    body: JSON.stringify({
      message_index: target.index,
      ...(target.messageId ? { message_id: target.messageId } : {}),
      ...(newContent === undefined ? {} : { new_content: newContent }),
      ...(caps.capabilities.user_model_switch_enabled && caps.selectedModelProviderId
        ? { model_provider_id: caps.selectedModelProviderId } : {}),
      mode_slug: modeSlug,
      chat_mode: mode.effort_locked ? mode.default_effort : chatMode,
    }),
    signal,
  });
}

import { chatDraftKey, readComposer } from '../stores/composerStore';
import { message } from 'antd';
import { t } from '../i18n';
import { createLoop, startLoop, resumeLoop } from '../api';
import { useChatStore } from '../stores';
import { isThinkingMode, type ChatMode } from '../stores/chatStore';
import { useModelCapabilitiesStore } from '../stores/modelCapabilitiesStore';
import { useLoopStore } from '../stores/loopStore';
import type { LoopPlanReq } from '../stores/loopStore';
import { processChatStream } from './chatStream';
import type { ChatItem, ChatMessage } from '../types';
import { newMessageUid } from '../utils/messageIdentity';

/**
 * Autonomous-loop stream: body / thinking / tools go through the same processor as normal chat; the
 * loop-only events are intercepted via onEvent and only drive the plan bar above the input box.
 * Shared by the send path and the refresh-resume path.
 *
 * `enableThinking`: the current chatMode on send, the active-run meta on resume.
 */
export async function processLoopStream(
  resp: Response,
  chatId: string,
  enableThinking?: boolean,
) {
  const et = enableThinking ?? isThinkingMode(useChatStore.getState().chatMode);
  return processChatStream(resp, {
    chatId,
    enableThinking: et,
    onEvent: (ev, api) => {
      const store = useLoopStore.getState();
      switch (ev.type) {
        // ── Loop structure: drives the "plan bar" above the input box ──
        case 'loop_started': {
          // On resume (after refresh) use it to rebuild the plan bar; the send path
          // already called startLivePlan earlier, so guard here to avoid resetting.
          const lpNow = store.livePlan;
          if (!lpNow || lpNow.chatId !== chatId) store.startLivePlan(chatId, String(ev.objective || ''));
          // Record loop_id — the "Continue" button uses it to resume the same loop
          // from the breakpoint (including the refresh-resume scenario).
          if (ev.loop_id) store.setLiveLoopId(String(ev.loop_id));
          return true;
        }
        case 'loop_resumed':
          return true;
        case 'loop_plan':
          store.setLivePlanReqs((ev.requirements as LoopPlanReq[]) || [], ev.objective as string | undefined);
          return true;
        case 'iteration_started':
          store.setLiveCurrent((ev.requirement_id as string) ?? null, ev.progress as string | undefined);
          return true;
        // The read-only review sub-agent drives the plan bar's "reviewing" hint, not the bubble.
        case 'loop_review_started':
          store.setLiveReviewing?.(true, (ev.requirement_id as string) ?? null);
          return true;
        case 'loop_review_result':
          store.setLiveReviewing?.(false, (ev.requirement_id as string) ?? null);
          return true;
        case 'requirement_passed':
          if (ev.requirement_id) store.markLivePassed(String(ev.requirement_id), ev.progress as string | undefined);
          return true;
        case 'loop_completed':
          store.finishLivePlan(String(ev.status || 'completed'));
          return true;
        case 'loop_error':
          if (api.hasText()) api.appendText('\n\n');
          api.appendText(`❌ ${String(ev.error || t('循环出错'))}`);
          api.refresh();
          return true;
        default:
          return false;
      }
    },
  });
}

/** Start or resume a loop with the chat's mode and model, then consume its stream. */
async function runLoopStream(
  open: typeof startLoop,
  loopId: string,
  chatId: string,
  chatMode: ChatMode,
  signal: AbortSignal,
) {
  const enableThinking = isThinkingMode(chatMode);
  // worker 模型跟随用户在会话里选定的模型，与普通聊天同源
  const { capabilities, selectedModelProviderId } = useModelCapabilitiesStore.getState();
  const resp = await open(loopId, {
    enable_thinking: enableThinking,
    // passed through verbatim: the backend sets reasoning_effort from it
    chat_mode: chatMode,
    ...(capabilities.user_model_switch_enabled && selectedModelProviderId ? { model_provider_id: selectedModelProviderId } : {}),
  }, signal, chatId);
  if (!resp.ok) throw new Error(t('循环启动失败: {status}', { status: resp.status }));
  return processLoopStream(resp, chatId, enableThinking);
}

/**
 * Autonomous-loop send in chat mode: the user message is the objective; create the loop in the chat's
 * project and follow it. Plan and progress live in the persisted plan bar above the input box.
 */
export async function sendLoopMode(
  abortControllersRef: React.MutableRefObject<Map<string, AbortController>>,
  { chatId: currentChatId, directMessage }: { chatId: string; directMessage?: string },
) {
  const {
    sendingChatIds, addSendingChatId, removeSendingChatId,
    updateStore, chatMode,
  } = useChatStore.getState();
  const draft = readComposer(chatDraftKey(currentChatId));
  const msg = directMessage?.trim() || draft.input.trim();
  if (!msg || sendingChatIds.has(currentChatId)) return;
  if (!currentChatId) {
    message.error(t('请先新建或选择一个对话。'));
    return;
  }

  const streamChatId = currentChatId;
  addSendingChatId(streamChatId);
  if (!directMessage) draft.consume(draft, ['text']);

  // 1) Optimistically render the user objective (the assistant placeholder bubble is created by the unified stream processor)
  const userMsg: ChatMessage = { role: 'user', content: msg, isMarkdown: false, uid: newMessageUid(true), ts: Date.now() };
  updateStore((prev) => {
    const c = prev.chats[currentChatId];
    const nextChat: ChatItem = {
      ...(c || { id: currentChatId, title: '新对话', createdAt: Date.now(), updatedAt: Date.now(), messages: [], favorite: false, pinned: false }),
      messages: [...(c?.messages || []), userMsg],
      updatedAt: Date.now(),
      title: c?.title && c.title !== '新对话' ? c.title : msg.slice(0, 18) || '新对话',
    };
    return { chats: { ...prev.chats, [currentChatId]: nextChat }, order: [currentChatId, ...(prev.order || []).filter((x) => x !== currentChatId)] };
  });

  // 2) Start the plan bar immediately (before the backend responds), then fill in requirements from the loop_plan event
  useLoopStore.getState().startLivePlan(currentChatId, msg);

  const ac = new AbortController();
  abortControllersRef.current.set(streamChatId, ac);

  try {
    // chat.projectId is the single source of truth: the worker and reviewer work inside that
    // project folder and publish via publish_site.
    const currentProjectId = useChatStore.getState().store.chats[currentChatId]?.projectId;
    const loop = await createLoop({
      title: msg.slice(0, 40),
      goal_spec: { objective: msg },
      chat_id: currentChatId,
      ...(currentProjectId ? { project_id: currentProjectId } : {}),
    });
    useLoopStore.getState().setLiveLoopId(loop.loop_id);
    const outcome = await runLoopStream(startLoop, loop.loop_id, currentChatId, chatMode, ac.signal);
    // The stream processor turns AbortError into a normal wrap-up, so the plan bar is settled here.
    if (outcome.aborted) useLoopStore.getState().finishLivePlan('cancelled');
  } catch (e: unknown) {
    const err = e as { name?: string; message?: string };
    if (err?.name !== 'AbortError') {
      message.error(t('自主循环失败：{msg}', { msg: err?.message || String(e) }));
    } else {
      useLoopStore.getState().finishLivePlan('cancelled');
    }
  } finally {
    abortControllersRef.current.delete(streamChatId);
    removeSendingChatId(streamChatId);
    useChatStore.getState().clearActiveRun(streamChatId);
  }
}

/**
 * "Continue" a disconnected / stopped loop: resume the loop_id recorded in the plan bar; the driver
 * picks up from feature_list.json in the persistent sandbox.
 */
export async function continueLoop(
  abortControllersRef: React.MutableRefObject<Map<string, AbortController>>,
  chatId: string,
) {
  const { sendingChatIds, addSendingChatId, removeSendingChatId } = useChatStore.getState();
  const targetId = chatId;
  if (!targetId || sendingChatIds.has(targetId)) return;
  const lp = useLoopStore.getState().livePlan;
  if (!lp || lp.chatId !== targetId || !lp.loopId) {
    message.error(t('找不到可继续的循环'));
    return;
  }
  const loopId = lp.loopId;

  addSendingChatId(targetId);
  useLoopStore.getState().reviveLivePlan();  // Revive the plan bar to "in progress"
  const ac = new AbortController();
  abortControllersRef.current.set(targetId, ac);

  try {
    const chatMode = useChatStore.getState().chatMode;
    const outcome = await runLoopStream(resumeLoop, loopId, targetId, chatMode, ac.signal);
    if (outcome.aborted) useLoopStore.getState().finishLivePlan('cancelled');
  } catch (e: unknown) {
    const err = e as { name?: string; message?: string };
    if (err?.name === 'AbortError') {
      useLoopStore.getState().finishLivePlan('cancelled');
    } else {
      useLoopStore.getState().finishLivePlan('failed');
      message.error(t('继续循环失败：{msg}', { msg: err?.message || String(e) }));
    }
  } finally {
    abortControllersRef.current.delete(targetId);
    removeSendingChatId(targetId);
    useChatStore.getState().clearActiveRun(targetId);
  }
}

import { recordTurnFailure } from './turnFailure';
import { t } from '../i18n';
import { cancelChatRun, followChatRun, getActiveChatRun, getLoop } from '../api';
import { processPlanExecuteStream, processPlanGenerateStream } from './usePlanMode';
import { useChatStore, useAuthStore } from '../stores';
import { processChatStream, hasStreamedRun, isRunCancelledByUser } from './chatStream';
import { reloadChatHistory } from './useChatInit';
import { processLoopStream } from './useLoopMode';
import { useLoopStore } from '../stores/loopStore';
import type { StreamingContext } from './streamingContext';
import { followRunStream, withRunFollowLock } from './runFollow';

export function createStreamRecovery(ctx: Pick<StreamingContext, 'abortControllersRef' | 'interruptedNoticeShownRef' | 'processRegenerateStream' | 'reconcileDurableSteerQueue' | 'reconcilingRef' | 'settleQueuedMessageAfterRun'> & { serverRunDiscoveryRef: { current: Set<string> } }) {

  /** The chat's run is already failed/cancelled on the server: clear the streaming state left in the UI
   *  (sendingChatIds, the last bubble's isStreaming). A failed run (server restart) also shows its reason once. */
  function cleanupZombieRunState(chatId: string, runStatus: string) {
    const store = useChatStore.getState();
    store.updateStore((prev) => {
      const c = prev.chats[chatId];
      if (!c) return { chats: prev.chats, order: prev.order };
      const msgs = [...(c.messages || [])];
      const last = msgs[msgs.length - 1];
      if (last?.role === 'assistant' && last.isStreaming) {
        msgs[msgs.length - 1] = { ...last, isStreaming: false };
      }
      return {
        chats: { ...prev.chats, [chatId]: { ...c, messages: msgs } },
        order: prev.order,
      };
    });
    store.removeSendingChatId(chatId);
    store.clearActiveRun(chatId);
    if (runStatus === 'failed' && !ctx.interruptedNoticeShownRef.current.has(chatId)) {
      ctx.interruptedNoticeShownRef.current.add(chatId);
      recordTurnFailure(chatId, t('服务重启，没有做完'));
    }
  }

  /** The chat has no local stream and no live run, yet its last assistant bubble
   *  still says isStreaming (the stream dropped, then the run was stopped or ended
   *  server-side). Wind it down so the turn clock stops. Returns whether it did. */
  function windDownStaleStreamingBubble(chatId: string, runStatus: string): boolean {
    const store = useChatStore.getState();
    if (store.sendingChatIds.has(chatId) || store.activeRuns[chatId]) return false;
    const msgs = store.store.chats[chatId]?.messages || [];
    const last = msgs[msgs.length - 1];
    if (!(last?.role === 'assistant' && last.isStreaming)) return false;
    cleanupZombieRunState(chatId, runStatus);
    return true;
  }

  /**
   * Resume an in-flight backend run after page refresh / chat switch.
   * Looks up the active run for this chat and pipes the SSE replay through
   * the same handler used for regenerate/edit. No-op if no active run.
   */
  async function reconcileLoopBar(
    chatId: string,
    active: Awaited<ReturnType<typeof getActiveChatRun>>,
  ) {
    const lp = useLoopStore.getState().livePlan;
    // Only handle a plan bar that belongs to this chat and still shows in-progress
    if (!lp || lp.chatId !== chatId || (lp.status && lp.status !== 'running')) return;
    // An active loop run will be followed by resumeRunIfAny's autonomous_loop branch → keep running
    if (active && active.run_id && active.kind === 'autonomous_loop'
      && (active.status === 'running' || active.status === 'pending')) return;
    // Otherwise the loop is no longer running — look up the real terminal state to wind down (treat as "cancelled/stopped" if unfindable)
    const TERMINAL = ['completed', 'cancelled', 'budget_exhausted', 'failed', 'awaiting_human'];
    let finalStatus = 'cancelled';
    if (lp.loopId) {
      try {
        const loop = await getLoop(lp.loopId, chatId);
        if (loop?.status && TERMINAL.includes(loop.status)) finalStatus = loop.status;
      } catch { /* if unfindable, wind down as cancelled */ }
    }
    // The user may have restarted the run during reconciliation; re-check to avoid a wrongful wind-down
    const cur = useLoopStore.getState().livePlan;
    if (cur && cur.chatId === chatId && (cur.status === 'running' || !cur.status)) {
      useLoopStore.getState().finishLivePlan(finalStatus);
    }
  }

  async function reconcileStalledRun(chatId: string) {
    if (ctx.reconcilingRef.current.has(chatId)) return;
    ctx.reconcilingRef.current.add(chatId);
    try {
      const uid = useAuthStore.getState().authUser?.user_id;
      let active: Awaited<ReturnType<typeof getActiveChatRun>> = null;
      try {
        active = await getActiveChatRun(chatId, uid);
      } catch {
        return; // 查不到就等下一轮：宁可继续转圈，也不要凭一次网络抖动拆掉正在跑的轮次
      }
      const live = !!active && (active.status === 'running' || active.status === 'pending');
      // 本地这条连接已经确定是死的（75 秒没有任何字节），先把它断掉，让气泡收尾
      ctx.abortControllersRef.current.get(chatId)?.abort();

      if (!live) {
        // 后端那轮已经终态：结束僵尸 UI，并把库里的最终消息拉回来——用户不用再手动刷新。
        cleanupZombieRunState(chatId, active?.status || 'completed');
        await reloadChatHistory(chatId);
        return;
      }

      // run 还活着 → 重挂。等 abort 的 finally 把 sendingChatIds 清掉，否则 resumeRunIfAny
      // 会被它自己的「正在发送就别插手」守卫挡回来。
      for (let i = 0; i < 12 && useChatStore.getState().sendingChatIds.has(chatId); i++) {
        await new Promise((r) => setTimeout(r, 250));
      }
      if (useChatStore.getState().sendingChatIds.has(chatId)) return; // 没让开就等下一轮
      await resumeRun(chatId);
    } finally {
      ctx.reconcilingRef.current.delete(chatId);
    }
  }

  /** 后端自己发起的那一轮（批量作业的播报 / 交付在同一会话里入队新 run）没有本地流：
   *  当前会话空闲时查一次，发现有活的 run 就照常跟随。 */
  async function attachServerStartedRun(chatId: string) {
    const store = useChatStore.getState();
    if (store.sendingChatIds.has(chatId) || store.activeRuns[chatId]) return false;
    let active: Awaited<ReturnType<typeof getActiveChatRun>> = null;
    try {
      active = await getActiveChatRun(chatId, useAuthStore.getState().authUser?.user_id);
    } catch {
      return false;
    }
    if (!active?.run_id || (active.status !== 'running' && active.status !== 'pending')) {
      // 本地没有流、后端也没有活的 run，最后一条助手气泡却还挂着 isStreaming：
      // 那一轮已经停了（被停止 / 断流后在服务端结束），收掉它，否则计时器会一直走。
      if (windDownStaleStreamingBubble(chatId, active?.status || 'completed')) {
        await reloadChatHistory(chatId);
      }
      ctx.settleQueuedMessageAfterRun(chatId, undefined, false);
      return true;
    }
    // 用户按过停止的那一轮：后端可能还没落终态，但用户的意图是终局的，不许重挂
    if (isRunCancelledByUser(active.run_id)) {
      windDownStaleStreamingBubble(chatId, 'cancelled');
      return true;
    }
    // 自己刚跑完那一轮的残影（本地流已收尾、后端还没落终态）——认错了会把同一轮重放成两个气泡
    if (hasStreamedRun(active.run_id)) return true;
    // 这轮的用户侧消息（唤醒指令）和助手行都是后端落的库；resumeRunIfAny 会先把历史
    // 拉齐、再以库里那行为基态接上流。
    return await resumeRunIfAny(chatId);
  }

  async function resumeRunIfAny(chatId: string) {
    if (ctx.reconcilingRef.current.has(chatId) || ctx.serverRunDiscoveryRef.current.has(chatId)) return false;
    ctx.serverRunDiscoveryRef.current.add(chatId);
    try {
      return await resumeRun(chatId);
    } finally {
      ctx.serverRunDiscoveryRef.current.delete(chatId);
    }
  }

  async function resumeRun(chatId: string) {
    const uid = useAuthStore.getState().authUser?.user_id;
    let active: Awaited<ReturnType<typeof getActiveChatRun>> = null;
    try {
      active = await getActiveChatRun(chatId, uid);
    } catch {
      return false;
    }
    const restoredQueued = useChatStore.getState().queuedMessages[chatId];
    const durableRunId = restoredQueued?.targetRunId || active?.run_id;
    if (durableRunId) await ctx.reconcileDurableSteerQueue(chatId, durableRunId);
    // A plan bar restored from localStorage may still read running after its run ended: align it with
    // the real loop state unless an active loop run is about to be followed below.
    await reconcileLoopBar(chatId, active);

    if (!active || !active.run_id) {
      windDownStaleStreamingBubble(chatId, 'completed');
      ctx.settleQueuedMessageAfterRun(chatId, undefined, false);
      return true;
    }
    // 用户已经按过停止：即便后端这一轮还挂着 running（协作式取消尚未落终态、
    // 或取消请求失败），也不许再挂上去重放——那正是"中断的任务又开始执行了"。
    // 顺手补一刀取消，让后端那轮真的停下来。
    if (isRunCancelledByUser(active.run_id)) {
      cancelChatRun(active.run_id, uid, chatId).catch(() => { /* noop */ });
      cleanupZombieRunState(chatId, 'cancelled');
      ctx.settleQueuedMessageAfterRun(chatId, undefined, false);
      return true;
    }
    if (active.status !== 'running' && active.status !== 'pending') {
      // The backend marks orphaned runs failed on restart, but this tab may still hold streaming state.
      cleanupZombieRunState(chatId, active.status);
      // 终态的行已经在库里定稿（正文、工具卡、错误或计划快照都在），拉一次就是最终样子。
      return await reloadChatHistory(chatId);
    }

    // The history loaded below already shows an instruction this run has read.
    if (useChatStore.getState().queuedMessages[chatId]?.status === 'applied') {
      useChatStore.getState().setQueuedMessage(chatId, null);
    }

    // Re-read state at the latest moment — user may have started a fresh send
    // during the active-run round-trip.
    if (useChatStore.getState().sendingChatIds.has(chatId)) return false;

    // activeRun 在锁外登记：即使本标签页没拿到跟随权，停止按钮也能取消该 run
    useChatStore.getState().setActiveRun(chatId, {
      runId: active.run_id,
      messageId: active.message_id,
      lastOffset: active.last_event_offset || 0,
    });

    // 跨标签页互斥：同一 run 只允许一个标签页跟随 SSE（问题17）。
    const activeRun = active;
    return await withRunFollowLock(active.run_id, async () => {
      if (useChatStore.getState().sendingChatIds.has(chatId)) return false;
      return await followActiveRun(chatId, activeRun, uid);
    }, false);
  }

  /** 实际跟随一个后台 run 的 SSE（plan / loop / 普通对话三种分支）。 */
  async function followActiveRun(
    chatId: string,
    active: NonNullable<Awaited<ReturnType<typeof getActiveChatRun>>>,
    uid: string | undefined,
  ) {
    const { addSendingChatId, removeSendingChatId } = useChatStore.getState();

    // Plan and loop runs replay their whole stream from offset 0, continuous with the pre-refresh progress.
    // A loop replay also rebuilds the plan bar; its run_started frame carries the message_id, so it takes
    // over the bubble history already rendered instead of drawing a second one.
    if (active.kind === 'plan_execute' || active.kind === 'plan_generate' || active.kind === 'autonomous_loop') {
      addSendingChatId(chatId);
      const ac = new AbortController();
      ctx.abortControllersRef.current.set(chatId, ac);
      const onSetCurrentPlanId = useChatStore.getState().setCurrentPlanId;
      try {
        const resp = await followChatRun(active.run_id, 0, ac.signal, uid, chatId);
        if (!resp.ok || !resp.body) return;
        if (active.kind === 'autonomous_loop') {
          await processLoopStream(resp, chatId, !!active.enable_thinking);
        } else if (active.kind === 'plan_generate') {
          await processPlanGenerateStream(resp, chatId, { onSetCurrentPlanId });
          // Pick up the DB-persisted assistant message + plan_snapshot
          await reloadChatHistory(chatId);
        } else if (active.plan_id) {
          await processPlanExecuteStream(resp, chatId, active.plan_id, {
            onSetCurrentPlanId,
            // The final message in the DB replaces client-built state, so the streaming flags wind down.
            onAfterComplete: (cid) => { void reloadChatHistory(cid); },
          });
        }
      } catch (e) {
        // A plan may have already finished in the DB; history is the final authority. A failed loop replay
        // stays silent — the final message arrives with the next refresh.
        if (active.kind !== 'autonomous_loop' && !(e instanceof Error && e.name === 'AbortError')) {
          await reloadChatHistory(chatId);
        }
      } finally {
        ctx.abortControllersRef.current.delete(chatId);
        removeSendingChatId(chatId);
        useChatStore.getState().clearActiveRun(chatId);
      }
      return;
    }

    // 历史先拉齐，再以库里那一行为基态接上流（与其它只读视图共用 followRunStream）。
    const abortController = new AbortController();
    ctx.abortControllersRef.current.set(chatId, abortController);
    let streamOutcome: Awaited<ReturnType<typeof processChatStream>> | undefined;

    try {
      const followed = await followRunStream(chatId, active, {
        signal: abortController.signal,
        consume: (response, id, opts) => ctx.processRegenerateStream(response, id, opts),
      });
      if (!followed.opened || !followed.outcome) return false;
      streamOutcome = followed.outcome;
      return streamOutcome.settled || streamOutcome.aborted;
    } catch (e) {
      return e instanceof Error && e.name === 'AbortError' && isRunCancelledByUser(active.run_id);
    } finally {
      ctx.abortControllersRef.current.delete(chatId);
      ctx.settleQueuedMessageAfterRun(
        chatId,
        streamOutcome?.bubbleUid,
        streamOutcome?.settled === true,
      );
    }
  }
return { cleanupZombieRunState, reconcileLoopBar, reconcileStalledRun, attachServerStartedRun, resumeRunIfAny, followActiveRun };
}

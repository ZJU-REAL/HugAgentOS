import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'antd';
import { useReadAtBottom } from '../../../hooks/useReadAtBottom';
import { useTaskNotificationStore } from '../../../stores/taskNotificationStore';
import { useCanvasStore } from '../../../stores/canvasStore';
import { MessageBody } from '../../chat/MessageBody';
import { ToolMessageContext } from '../../tool/ToolMessageContext';
import { SkeletonLines } from '../../common/LoadState';
import { Blank } from '../../ui';
import { personalApi, errorText, type PersonalTask } from '../api';
import { elapsed } from '../shared/when';
import { subscribePersonalChanges } from '../shared/liveFeed';
import { t } from '../../../i18n';
import { DecisionCard } from './DecisionCard';
import { decisionsOf } from './decisions';
import { isTerminal } from './taskState';
import { useTaskThread } from './useTaskThread';

/** The task as the server has it now; the canvas outlives the page that opened it. */
function useLiveTask(opened: PersonalTask) {
  const [task, setTask] = useState(opened);
  const [gone, setGone] = useState(false);
  const refresh = useCallback(async () => {
    const found = (await personalApi.monitor()).tasks.find(item => item.id === opened.id);
    if (found) setTask(found); else setGone(true);
  }, [opened.id]);
  useEffect(() => {
    const read = () => { void refresh().catch(() => undefined); };
    return subscribePersonalChanges(signal => { if (signal.type !== 'down') read(); });
  }, [refresh]);
  return { task, gone, refresh };
}

function statusText(task: PersonalTask) {
  if (task.status === 'running') return task.progress || t('执行中');
  if (task.status === 'queued') return t('排队');
  if (task.status === 'completed') return task.outcome === 'dropped' ? t('不用处理') : t('已完成');
  if (task.status === 'cancelled') return t('已取消');
  return task.waiting_reason || (task.status === 'failed' ? t('执行失败') : t('待处理'));
}

/** A background task's whole conversation, with its state and what can be done about it underneath. */
export function TaskCanvas({ opened }: { opened: PersonalTask }) {
  const { task, gone, refresh } = useLiveTask(opened);
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const [busy, setBusy] = useState(false);
  const notice = useTaskNotificationStore(s => s.notices['personal:' + task.id]);
  const acknowledge = useCallback(() => { if (notice) useTaskNotificationStore.getState().markSeen(notice.key, notice.id); }, [notice]);
  const { thread, messages, hasOlder, loadOlder, error, setError } = useTaskThread(task.id, task.status, task.run_id);
  const chatId = thread?.chat_id || '';
  useReadAtBottom(viewport, !!notice && !notice.seen && thread?.task_run_id === task.run_id && thread?.task_status === task.status
    && messages.some(m => m.messageId === thread?.terminal_message_id && !m.isStreaming) && ['completed', 'failed'].includes(task.status), acknowledge);
  // Opens at the newest message, like any conversation.
  const placed = useRef(false);
  useEffect(() => {
    if (!viewport || !messages.length || placed.current) return;
    placed.current = true;
    viewport.scrollTo({ top: viewport.scrollHeight });
  }, [viewport, messages.length]);

  const fail = (exc: unknown) => setError(errorText(exc));
  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    try { await action(); await refresh(); } catch (exc) { fail(exc); } finally { setBusy(false); }
  }
  if (gone) return <Blank title={t('该任务不存在')} action={<Button size="small" onClick={() => useCanvasStore.getState().closeCanvas()}>{t('关闭')}</Button>} />;
  const decision = decisionsOf([task], undefined, Date.parse(task.updated_at || '') || 0)[0];
  const card = decision && decision.kind !== 'stopped' && decision.kind !== 'question' ? decision : undefined;
  return <div className="pa-task" data-testid="pa-task">
    <div ref={setViewport} className="pa-task-conversation" data-testid="task-conversation" data-chat-id={thread?.chat_id}>
      {!thread && !error && <SkeletonLines rows={5} />}
      {messages.map((row, index) => <div className={'jx-msg ' + (row.role === 'user' ? 'user' : 'assistant')} key={row.uid}><div className={'jx-msgInner' + (row.role === 'user' ? ' user' : '')}><div className="jx-msgContent">
        <ToolMessageContext.Provider value={{ chatId, messageId: row.messageId, messageUid: row.uid, readOnly: true }}><MessageBody m={row} messageIndex={index} currentChatId={chatId} /></ToolMessageContext.Provider>
      </div></div></div>)}
      {card && <DecisionCard key={card.key} decision={card} onDone={refresh} onError={fail} />}
      {task.question && task.status === 'waiting' && <p className="pa-muted">{t('请在对话中回答：{question}', { question: task.question })}</p>}
    </div>
    <div className="pa-bar" role="status">
      <span className={task.status === 'failed' || error ? 'pa-error' : undefined}>{error || statusText(task)}</span>
      {hasOlder && <Button type="text" size="small" onClick={() => void loadOlder()}>{t('更早的消息')}</Button>}
      {!isTerminal(task) && task.status !== 'waiting' && <Button size="small" loading={busy} onClick={() => void act(() => personalApi.cancel(task.id))}>{t('停止')}</Button>}
      {decision?.kind === 'stopped' && <Button size="small" type="primary" loading={busy} onClick={() => void act(() => personalApi.retry(task.id))}>{t('重试')}</Button>}
      {isTerminal(task) && task.updated_at && <small>{t('{time}前', { time: elapsed(task.updated_at) })}</small>}
    </div>
  </div>;
}

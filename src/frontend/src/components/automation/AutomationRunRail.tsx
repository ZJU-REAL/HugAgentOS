import { createPortal } from 'react-dom';
import { usePortalHost } from '../../hooks/usePortalHost';
import { useCanvasStore } from '../../stores/canvasStore';
import { useChatStore } from '../../stores/chatStore';
import AutomationTaskRail from './AutomationTaskRail';

/** 打开定时任务的结果对话时，在对话旁边放上这个任务的栏。画布打开时让出位置。 */
export default function AutomationRunRail() {
  const chatId = useChatStore(s => s.currentChatId);
  const taskId = useChatStore(s => s.store.chats[s.currentChatId]?.automationTaskId);
  const covered = useChatStore(s => !!s.toolResultPanel);
  const canvasOpen = useCanvasStore(s => s.isOpen);
  const row = usePortalHost(() => document.querySelector('.jx-primaryPane > .jx-mainRow'));
  if (!row || !taskId || taskId === 'new' || canvasOpen || covered) return null;
  return createPortal(<AutomationTaskRail key={taskId} taskId={taskId} chatId={chatId} />, row);
}

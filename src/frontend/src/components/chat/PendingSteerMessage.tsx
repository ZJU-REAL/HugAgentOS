import { useChatStore } from '../../stores';
import { chatInvocationMessageProps } from '../../utils/chatInvocation';
import { MessageBody } from './MessageBody';

/**
 * A message sent into a running turn: it shows as an ordinary user message at once. The server
 * stores it when the run reads it, and that stored row then takes this one's place.
 */
export function PendingSteerMessage({ chatId, position }: { chatId: string; position: number }) {
  const queued = useChatStore((s) => s.queuedMessages[chatId]);
  if (!queued || queued.status === 'queued') return null;
  const m = {
    role: 'user' as const, content: queued.content, isMarkdown: false, uid: queued.id, ts: queued.createdAt,
    ...chatInvocationMessageProps(queued.invocation ?? {}),
  };
  return (
    <div className="jx-msg user">
      <div className="jx-msgInner user">
        <div className="jx-msgContent"><MessageBody m={m} messageIndex={position} currentChatId={chatId} /></div>
      </div>
    </div>
  );
}

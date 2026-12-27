import { createContext, useContext } from 'react';
import type { ToolCall } from '../../types';

/**
 * 工具卡属于哪条消息：历史里的工具结果只下发梗概，展开时凭它回后端取全文（见 `getToolCallResult`）。
 * 值为 null（没有落库消息的场景）时只显示手上这份内容。
 */
export interface ToolMessageIdentity {
  chatId: string;
  /** Inherited fork results are snapshots, never live control surfaces. */
  readOnly?: boolean;
  /** Stable local identity, including messages still streaming. */
  messageUid?: string;
  /** 消息尚未落库（正在流式输出）时为空。 */
  messageId?: string;
  /** 退出智能路由，用 `modeSlug` 重答这一轮；只读历史、公开对话等不能重答的场景不提供。 */
  rerunWithMode?: (modeSlug: string) => void;
}

export const ToolMessageContext = createContext<ToolMessageIdentity | null>(null);

export function useToolMessageIdentity(): ToolMessageIdentity | null {
  return useContext(ToolMessageContext);
}

/** The message that stores `tool`: its own owner when the shown answer was joined from several. */
export function useOwningMessage(tool: Pick<ToolCall, 'owner'>): ToolMessageIdentity | null {
  const identity = useToolMessageIdentity();
  return identity && tool.owner ? { ...identity, ...tool.owner } : identity;
}

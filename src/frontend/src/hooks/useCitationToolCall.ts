import { useEffect, useState } from 'react';
import { getToolCallResult } from '../api';
import { useChatStore } from '../stores/chatStore';
import { needsFullOutput } from '../utils/mcpResult';
import { normalizeToolId } from '../utils/toolMatching';
import type { ChatMessage, CitationItem, ToolCall } from '../types';

/** Where a citation is shown: the call it cites is in this message or an earlier one of the chat. */
export interface CitationOrigin { chatId: string; messageUid?: string; }

function findCall(messages: ChatMessage[], origin: CitationOrigin, citation: CitationItem): { message: ChatMessage; tool: ToolCall } | null {
  const id = normalizeToolId(citation.tool_id);
  if (!id) return null;
  const own = origin.messageUid ? messages.findIndex((message) => message.uid === origin.messageUid) : -1;
  for (let i = own >= 0 ? own : messages.length - 1; i >= 0; i -= 1) {
    const tool = messages[i].toolCalls?.find((call) => normalizeToolId(call.id) === id && call.name === citation.tool_name);
    if (tool) return { message: messages[i], tool };
  }
  return null;
}

/** The tool call behind a citation. History keeps only an outline of large results, so the full one is fetched when needed. */
export function useCitationToolCall(citation: CitationItem, origin: CitationOrigin | null): { tool: ToolCall | null; loading: boolean } {
  const messages = useChatStore((s) => (origin ? s.store.chats[origin.chatId]?.messages : undefined));
  const [failed, setFailed] = useState(false);
  const found = origin && messages ? findCall(messages, origin, citation) : null;
  const chatId = origin?.chatId;
  const messageId = found?.message.messageId;
  const toolId = found?.tool.id;
  const pending = !!found && needsFullOutput(found.tool) && !!messageId && !!toolId && !failed;

  useEffect(() => {
    if (!pending || !chatId || !messageId || !toolId) return undefined;
    let current = true;
    getToolCallResult(chatId, messageId, toolId).then(
      (detail) => { if (current) useChatStore.getState().applyToolCallOutput(chatId, messageId, toolId, detail.result); },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [pending, chatId, messageId, toolId]);

  return { tool: found?.tool ?? null, loading: pending };
}

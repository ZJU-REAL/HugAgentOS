import { CornerDownLeft, CornerUpLeft, PanelRight } from 'lucide-react';
import { t } from '../../../i18n';
import { useSideChatStore } from '../../../stores/sideChatStore';
import { useCanvasStore } from '../../../stores/canvasStore';
import { isMobileViewport } from '../../../hooks/useIsMobileViewport';
import type { ChatMessage, QuotedFollowUp } from '../../../types';
import { quoteInto } from '../../../utils/quotedFollowUp';
import { quoteIntoChat } from '../../canvas/selection/canvasChat';
import type { SelectionAction, SelectionSnapshot } from '../../common/selection/useSelectionToolbar';

type SelectionSurface = 'main' | 'side';

interface SelectionActionInput {
  chatId: string;
  message: Pick<ChatMessage, 'ts' | 'messageId' | 'isStreaming'>;
  surface: SelectionSurface;
  /** Required on the side surface: the chat "带回主对话" quotes into. */
  parentChatId?: string;
  /** Main surface: false for a local draft not on the server yet — the backend has nothing to inject. */
  canAskInSide?: boolean;
}

/** The selection toolbar's actions on a message; copy is built into the toolbar itself. */
export function buildSelectionActions({ chatId, message, surface, parentChatId, canAskInSide = true }: SelectionActionInput): SelectionAction[] {
  const fromMessage = (text: string): QuotedFollowUp => ({ text, source: { kind: 'message', ts: message.ts } });
  const followUp: SelectionAction = {
    key: 'quote',
    label: t('追问'),
    icon: <CornerDownLeft />,
    run: ({ text }: SelectionSnapshot) => { quoteInto(chatId, fromMessage(text)); },
  };
  if (surface === 'side') {
    const actions: SelectionAction[] = [followUp];
    if (parentChatId) {
      actions.push({
        key: 'bringBack',
        label: t('带回主对话'),
        icon: <CornerUpLeft />,
        // The source message lives in the side chat, so the parent gets the text alone.
        run: ({ text }: SelectionSnapshot) => {
          if (!quoteIntoChat(parentChatId, { text })) return;
          // On phones the canvas covers the main chat: show the composer the quote went into.
          if (isMobileViewport()) useCanvasStore.getState().closeCanvas();
        },
      });
    }
    return actions;
  }
  const blocked = !canAskInSide || !!message.isStreaming;
  return [
    followUp,
    {
      key: 'sideChat',
      label: t('在侧边提问'),
      icon: <PanelRight />,
      disabled: blocked,
      hint: blocked
        ? (message.isStreaming ? t('回答生成完成后才能在侧边提问') : t('发送第一条消息后才能在侧边提问'))
        : t('在右侧开一段侧边对话，不打断当前对话'),
      run: ({ text }: SelectionSnapshot) => {
        void useSideChatStore.getState().open(chatId, message.messageId, fromMessage(text));
      },
    },
  ];
}

import { useContext } from 'react';
import { UNSAFE_LocationContext } from 'react-router';
import { isConversationPath } from '../../../routing/navigation';
import { useChatStore } from '../../../stores';
import { useCanvasStore, type CanvasArtifact } from '../../../stores/canvasStore';
import type { QuotedFollowUp } from '../../../types';
import { quoteInto } from '../../../utils/quotedFollowUp';

/**
 * The chat this canvas sits beside, i.e. the composer a quote should land in. The
 * canvas is one global side panel: it belongs to whichever conversation is on screen,
 * and to none when it was opened from My Space, a project overview or an app page.
 */
export function useCanvasChatId(): string | null {
  // Read the router's location without useLocation(): the canvas is also mounted
  // outside a router (previews, fixtures), and there it simply belongs to no chat.
  const pathname = useContext(UNSAFE_LocationContext)?.location.pathname;
  const currentChatId = useChatStore((s) => s.currentChatId);
  return pathname !== undefined && isConversationPath(pathname) && currentChatId ? currentChatId : null;
}

/** A quote taken from a file open in the canvas. */
export function fileQuote(artifact: Pick<CanvasArtifact, 'file_id' | 'name'>, text: string, locator?: string | null): QuotedFollowUp {
  return {
    text,
    source: { kind: 'file', fileId: artifact.file_id, fileName: artifact.name, ...(locator ? { locator } : {}) },
  };
}

/** Put a quote (and optionally a ready-to-edit prompt) into that chat's composer. Never sends. */
export function quoteIntoChat(chatId: string, quote: QuotedFollowUp, prompt?: string): boolean {
  if (!quoteInto(chatId, quote, prompt)) return false;
  // A fullscreen canvas hides the composer the quote just went into.
  const canvas = useCanvasStore.getState();
  if (canvas.isFullscreen) canvas.setCanvasFullscreen(false);
  return true;
}

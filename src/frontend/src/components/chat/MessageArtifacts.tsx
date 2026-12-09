import { collectMessageArtifacts } from '../../utils/messageArtifacts';
import type { ChatMessage } from '../../types';
import { DeliveredFiles, type ArtifactRef } from './DeliveredFiles';
  /** Render file download/image artifact cards */
export function MessageArtifacts({ m, currentChatId }: { m: ChatMessage; currentChatId: string }) {
    if (!m.toolCalls || m.isStreaming) return null;
    const artifacts = collectMessageArtifacts(m) as ArtifactRef[];
    if (artifacts.length === 0) return null;
    return <DeliveredFiles artifacts={artifacts} chatId={currentChatId} />;
}

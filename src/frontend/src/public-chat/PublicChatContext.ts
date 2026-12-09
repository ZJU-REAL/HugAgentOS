import { createContext, useContext } from 'react';
export interface PublicChatInfo {
  id: string;
  kind: 'agents' | 'projects';
  name: string;
  description: string;
  /** 智能体的开场白；项目和没设置的智能体为空。 */
  welcome_message?: string;
  suggested_questions: string[];
  visitor_id: string;
  chats: Record<string, unknown>[];
}
export const PublicChatContext = createContext<PublicChatInfo | null>(null);
export const usePublicChat = () => useContext(PublicChatContext);

import { isHybridDual, isLocalChat } from '../../api';
import { useChatStore } from '../../stores';
import { useLocalPlane, type LocalPlane } from '../desktop/hybrid/localPlane';

/** 这段对话跑在本机时本机执行面的状态；云端对话和非双模式恒为 ready。 */
export function useChatLocalPlane(chatId: string): LocalPlane {
  // 放在 selector 里：会话换项目/换位置写进 store 时跟着重算（isLocalChat 本身不是响应式的）。
  const local = useChatStore(() => isHybridDual() && isLocalChat(chatId));
  const plane = useLocalPlane();
  return local ? plane : 'ready';
}

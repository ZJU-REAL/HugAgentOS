import type { ToolCall } from '../../../types';
import { PREVIEW_LEN } from '../../../constants/tools';

export const preview = (s: string) => s.length > PREVIEW_LEN ? s.slice(0, PREVIEW_LEN) + '…' : s;

/** Resolve display-time tool status — 'running' counts only while the message still streams.
 *  中断不能并进 success：流收尾时没拿到结果的调用会标成 interrupted（见 hooks/chatStream.ts），
 *  抹平后就是一张"成功但没有输出"的卡，异常照样隐形。 */
export function computeEffectiveStatus(
  tool: Pick<ToolCall, 'status'>,
  isStreaming?: boolean,
): 'running' | 'success' | 'error' | 'interrupted' {
  const raw = tool.status ?? 'success';
  if (raw === 'error' || raw === 'interrupted') return raw;
  if (raw === 'running') return isStreaming ? 'running' : 'success';
  return 'success';
}

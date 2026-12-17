import type { ChatMessage, MessageSegment, StoredSegment, ThinkingBlock } from '../types';
import { isSingleHanCharacter, liftTrailingSegmentsAboveFinalText } from './streamSegments';
import { parseCompactionProgress } from './compactionProgress';

/** 把落库的一段正文并进段落表：去掉首尾空白，紧接在正文段后面时以空行续接。 */
function appendStoredText(text: string, segments: MessageSegment[]): void {
  const trimmed = text.trim();
  if (!trimmed) return;
  const last = segments[segments.length - 1];
  if (last?.type === 'text') last.content = `${last.content}\n\n${trimmed}`;
  else segments.push({ type: 'text', content: trimmed });
}

/**
 * 按落库的段落表还原一条历史消息的展示形态。
 *
 * 正文、思考、工具卡片的先后，在实时流式的那一刻就已经确定，落库时原样记进
 * `metadata.segments`，这里照着渲染即可——不做任何位置反推。段落表里正文片段内联，
 * 思考与工具卡片按下标引用各自的列。
 */
function renderStoredSegments(
  stored: StoredSegment[],
  toolCalls: ChatMessage['toolCalls'],
  thinking: ThinkingBlock[] | undefined,
): { segments: MessageSegment[] | undefined; cleanContent: string } {
  const segments: MessageSegment[] = [];
  const placedTools = new Set<number>();

  stored.forEach((entry) => {
    if (entry.type === 'text') {
      appendStoredText(entry.text || '', segments);
      return;
    }
    if (entry.type === 'compaction') {
      const progress = parseCompactionProgress(entry.progress);
      if (progress) segments.push({ type: 'compaction', compaction: progress });
      return;
    }
    if (entry.type === 'thinking') {
      const block = thinking?.[entry.index];
      if (block?.content) segments.push({ type: 'thinking', content: block.content });
      return;
    }
    if (toolCalls && entry.index >= 0 && entry.index < toolCalls.length) {
      placedTools.add(entry.index);
      segments.push({ type: 'tool', toolIndex: entry.index });
    }
  });

  // 附件伪工具卡（attachArtifactsToToolCalls 在加载后追加的 artifact_*）不在段落表
  // 里，它们描述的是本条消息的产物，排在最后。
  (toolCalls ?? []).forEach((_, index) => {
    if (!placedTools.has(index)) segments.push({ type: 'tool', toolIndex: index });
  });

  // 与实时视图一致的碎片归并：思考型模型偶尔把下一句的首个汉字与工具调用同轮吐出，
  // 实时侧用 deferThinkingTextFragmentBeforeTool 把它挪到工具卡之后的正文开头——
  // 历史照做同样的归并，刷新前后才逐字一致。
  for (let i = segments.length - 2; i >= 0; i--) {
    const seg = segments[i];
    if (seg.type !== 'text' || !isSingleHanCharacter(seg.content || '')) continue;
    if (segments[i + 1]?.type !== 'tool') continue;
    const followsProcess = segments
      .slice(0, i)
      .some((s) => s.type === 'tool' || s.type === 'thinking');
    if (!followsProcess) continue;
    const next = segments.slice(i + 1).find((s) => s.type === 'text');
    if (!next) continue;
    next.content = (seg.content || '') + (next.content || '');
    segments.splice(i, 1);
  }
  // 硬规则：工具卡/思考块不允许落在正文末尾之后——最终答案必须是消息的最后一段。
  liftTrailingSegmentsAboveFinalText(segments);

  const lastToolIdx = segments.map((s) => s.type).lastIndexOf('tool');
  const tailText = segments
    .slice(lastToolIdx + 1)
    .filter((s) => s.type === 'text')
    .map((s) => s.content || '')
    .join('\n\n');
  return {
    segments: segments.length > 0 ? segments : undefined,
    // 抬升后有正文就必以正文收尾，所以末尾正文为空即整条没有正文。
    cleanContent: tailText,
  };
}

/**
 * 还原一条历史消息：有落库的段落表就照它渲染，没有就只给正文。
 *
 * 没有段落表的老消息**不做顺序反推**——展示顺序在当时没有被记下来，猜出来的顺序
 * 只会是错的。这类消息退化成「正文 + 工具卡片」的堆叠展示。思考只来自独立的
 * thinking 列，正文原样展示。
 */
export function buildHistorySegments(
  rawContent: string,
  rawToolCalls?: ChatMessage['toolCalls'],
  thinking?: ThinkingBlock[],
  storedSegments?: StoredSegment[] | null,
): { segments: MessageSegment[] | undefined; cleanContent: string } {
  if (Array.isArray(storedSegments) && storedSegments.length > 0) {
    return renderStoredSegments(storedSegments, rawToolCalls, thinking);
  }
  return { segments: undefined, cleanContent: rawContent.trim() };
}

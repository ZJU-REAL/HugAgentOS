import { useCanvasPane } from './useCanvasPane';
import { ChevronLeft, ChevronRight, Copy, LoaderCircle } from 'lucide-react';
import { Button, message as toast } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import { getToolCallResult } from '../../api';
import { t } from '../../i18n';
import { useChatStore } from '../../stores';
import type { SubagentPanelTarget } from '../../stores/canvasStore';
import type { ChatMessage, ToolCall } from '../../types';
import { subagentDisplayText, subagentStatus } from '../../utils/subagentView';
import { CitationMarkdownBlock } from '../citation';
import { ElapsedTimer } from '../common';
import { SubagentStatus } from '../tool/SubagentCallRow';
import { useSubagentIdentity } from '../../hooks/useSubagentIdentity';
import { ToolRunShell } from '../tool/ToolRunShell';
import { groupExecutionRuns } from '../../utils/executionRuns';
import { ToolMessageContext } from '../tool/ToolMessageContext';
import { useCanvasStore, subagentTabId } from '../../stores/canvasStore';
import { copyToClipboard } from '../../utils/clipboard';
import { DockButton, DockGroup, ViewerDock, ViewerMessage } from '../file/viewer';
import { IconButton } from '../ui';
import { CanvasFrame } from './CanvasFrame';
import { quoteIntoChat } from './selection/canvasChat';

export function SubagentSidebarPanel() {
  const target = useCanvasPane((state) => state.subagentTarget);
  const message = useChatStore((state) => target
    ? state.store.chats[target.chatId]?.messages.find((item) => item.uid === target.messageUid)
    : undefined);
  const tool = message?.toolCalls?.find((item) => item.id === target?.toolId);
  return <CanvasFrame label={t('子智能体')}>
    {target && message && tool
      ? <SubagentDetail key={`${target.messageUid}:${target.toolId}`} target={target} message={message} tool={tool} />
      : <div className="jx-canvas-body"><ViewerMessage text={t('暂无执行记录')} /></div>}
  </CanvasFrame>;
}

function SubagentDetail({ target, message, tool }: { target: SubagentPanelTarget; message: ChatMessage; tool: ToolCall }) {
  const agent = useSubagentIdentity(tool);
  const running = subagentStatus(tool, message.isStreaming) === 'running';
  const body = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  // Text already streamed before the panel opened is shown at once; only later deltas fade in.
  const [revealSnapshot] = useState(() => Date.now());
  const applyOutput = useChatStore((state) => state.applyToolCallOutput);
  const loadOutput = useCallback(async () => {
    if (!message.messageId || !tool.id) return;
    setLoading(true);
    setFailed(false);
    try {
      const detail = await getToolCallResult(target.chatId, message.messageId, tool.id);
      applyOutput(target.chatId, message.messageId, tool.id, detail.result);
    } catch { setFailed(true); }
    finally { setLoading(false); }
  }, [target.chatId, message.messageId, tool.id, applyOutput]);
  useEffect(() => {
    if (tool.outputTruncated && !tool.outputLoaded) void loadOutput();
  }, [tool.outputTruncated, tool.outputLoaded, loadOutput]);
  useEffect(() => {
    if (!following.current) return;
    const frame = requestAnimationFrame(() => {
      if (body.current) body.current.scrollTop = body.current.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [tool, running]);

  const transcript: ChatMessage = {
    ...message, uid: `${message.uid}:${tool.id}`, ts: tool.timestamp ?? message.ts, isStreaming: running,
    toolCalls: [], segments: [], content: '', isMarkdown: true,
  };
  for (const step of tool.subSteps || []) {
    if (step.kind === 'tool') {
      transcript.segments!.push({ type: 'tool', toolIndex: transcript.toolCalls!.length });
      transcript.toolCalls!.push({ id: step.toolId, name: step.name || 'tool', displayName: step.displayName,
        input: step.input, inputText: step.inputText, output: step.output, status: step.status });
    } else {
      transcript.segments!.push({ type: step.kind === 'content' ? 'text' : 'thinking', content: step.text || '' });
    }
  }
  const result = subagentDisplayText(tool.output, tool.subagentName || agent.name);
  if (result) {
    const last = transcript.segments!.at(-1);
    // The final tool response can wrap the already-streamed answer; replace its
    // final text segment rather than printing the same answer twice.
    if (last?.type === 'text' && last.content?.trim() && result.includes(last.content.trim())) last.content = result;
    else transcript.segments!.push({ type: 'text', content: result });
  }
  const { runs, suppressedIdx } = groupExecutionRuns(transcript);
  const runByAnchor = new Map(runs.map((run) => [run.anchor, run]));
  const siblings = (message.toolCalls || []).filter((item) => item.name === 'call_subagent' && item.id);
  const position = siblings.findIndex((item) => item.id === tool.id);
  // Stepping through the agents of one answer stays in this tab.
  const openSibling = (delta: number) => {
    const next = siblings[(position + delta + siblings.length) % siblings.length];
    const store = useCanvasStore.getState();
    store.openSubagent({ ...target, toolId: next.id!, agent: {
      agent_id: String(next.input?.agent_id || ''), name: next.subagentName || t('子智能体'), avatar: null,
    } });
    store.closeTab(subagentTabId(target));
  };
  return <>
    <div className="jx-canvas-body" ref={body} onScroll={() => {
      const element = body.current;
      if (element) following.current = element.scrollHeight - element.scrollTop - element.clientHeight < 72;
    }}>
      <div className="jx-subagentDetail">
      <div className="jx-msg assistant">
        <ToolMessageContext.Provider value={null}>
          {transcript.segments!.map((segment, index) => {
            const key = `${transcript.uid}:${index}`;
            const run = runByAnchor.get(index);
            if (run) return <ToolRunShell key={key} steps={run.steps} isStreaming={running} />;
            if (suppressedIdx.has(index)) return null;
            if (segment.type !== 'text' || !segment.content) return null;
            return <div key={key} className={`jx-bubble jx-md${running && index === transcript.segments!.length - 1 ? ' streaming' : ''}`}>
              <CitationMarkdownBlock className="jx-msgText" text={segment.content} isMarkdown
                citations={message.citations || []} messageIsStreaming={running} streamingSnapshot={revealSnapshot} />
            </div>;
          })}
        </ToolMessageContext.Provider>
      </div>
      {loading && <p className="jx-subagentDetail-note" role="status"><LoaderCircle className="jx-viewerState-spin" />{t('正在加载完整结果')}</p>}
      {failed && <p className="jx-subagentDetail-note" role="alert"><span>{t('完整结果加载失败')}</span>
        <Button size="small" onClick={() => void loadOutput()}>{t('重试')}</Button></p>}
      </div>
    </div>
    <div className="jx-canvas-dock"><ViewerDock label={t('子智能体')}>
      <DockGroup>
        {siblings.length > 1 && <IconButton label={t('上一个')} icon={<ChevronLeft />} onClick={() => openSibling(-1)} />}
        <span className="jx-subagentDetail-name">
          <SubagentStatus tool={tool} isStreaming={message.isStreaming} />
          <strong>{agent.name}</strong>
          {running && tool.timestamp ? <ElapsedTimer startTs={tool.timestamp} /> : null}
          {!running && tool.durationMs != null && <span>{t('{n} 秒', { n: Math.max(1, Math.round(tool.durationMs / 1000)) })}</span>}
        </span>
        {siblings.length > 1 && <IconButton label={t('下一个')} icon={<ChevronRight />} onClick={() => openSibling(1)} />}
      </DockGroup>
      {siblings.length > 1 && <DockGroup><span className="jx-dock-note">{position + 1} / {siblings.length}</span></DockGroup>}
      {result && !running && <DockGroup>
        <IconButton label={t('复制结果')} icon={<Copy />} onClick={() => { void copyToClipboard(result).then((ok) => { if (ok) toast.success(t('已复制')); }); }} />
        <DockButton onClick={() => quoteIntoChat(target.chatId, { text: result })}>{t('引用到主对话')}</DockButton>
      </DockGroup>}
    </ViewerDock></div>
  </>;
}

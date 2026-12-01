import { useMemo, useState } from 'react';
import { CloudOutlined, CodeOutlined, FolderOutlined, LaptopOutlined, LoadingOutlined, SettingOutlined, UnorderedListOutlined } from '@ant-design/icons';
import { message, Tooltip } from 'antd';
import { motion, useReducedMotion } from 'motion/react';
import { t } from '../../i18n';
import { useChatStore } from '../../stores/chatStore';
import { fileTabId, subagentTabId, useCanvasStore } from '../../stores/canvasStore';
import { useSubagentIdentity } from '../../hooks/useSubagentIdentity';
import { subagentStatus } from '../../utils/subagentView';
import { formatClock } from '../../utils/elapsed';
import { formatTokens } from '../../utils/contextUsage';
import { parseServerTime } from '../../utils/date';
import { DUR, EASE } from '../../utils/motionTokens';
import type { ChatMessage, CommandTaskBrief, JobBrief } from '../../types';
import { AgentIcon } from '../agent/AgentIcon';
import { ElapsedTimer } from '../common';
import { CONTEXT_CATEGORIES, useContextUsageView } from '../chat/useContextUsageView';
import { SubagentStatus } from '../tool/SubagentCallRow';
import { openSubagentTab } from '../tool/openSubagentTab';
import { ToolCapabilityIcon } from '../tool/ToolCapabilityIcon';
import { useToolCapabilityResolver } from '../../hooks/useToolCapability';
import { useCatalogStore } from '../../stores/catalogStore';
import { MonitorCard } from './MonitorCard';
import { MonitorFileRow } from './MonitorFileRow';
import { ScheduledTaskCard } from './ScheduledTaskCard';
import { SideChatCard } from './SideChatCard';
import { cachePerTool, collectFiles, collectSubagents, collectTurnCapabilities, countToolCalls, type MonitorSubagent } from './runMonitorData';
import { isLiveCommand, isLiveJob, useBackgroundTasks } from './useBackgroundTasks';
import { useChatProject } from './useChatProject';
import ProjectEnvironmentModal from '../projects/ProjectEnvironmentModal';
import { projectSpaceLocation } from '../projects/projectFolderLocation';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import './RunMonitorRail.css';

function SubagentRow({ item, chatId, active }: { item: MonitorSubagent; chatId: string; active: boolean }) {
  const { tool, messageUid, isStreaming } = item;
  const agent = useSubagentIdentity(tool);
  const status = subagentStatus(tool, isStreaming);
  return (
    <button
      type="button"
      className="jx-runMonitor-row"
      data-active={active || undefined}
      onClick={() => openSubagentTab(tool, agent, { chatId, messageUid })}
      aria-label={t('查看智能体「{name}」的执行过程', { name: agent.name })}
    >
      <span className="jx-runMonitor-lead"><AgentIcon agent={agent} size={20} /></span>
      <span className="jx-runMonitor-name">{agent.name}</span>
      {status === 'running' && tool.timestamp
        ? <ElapsedTimer startTs={tool.timestamp} className="jx-runMonitor-meta" />
        : (tool.durationMs ?? 0) >= 1000 && <span className="jx-runMonitor-meta">{formatClock(tool.durationMs! / 1000)}</span>}
      {/* Finished runs stay quiet: only running, failed or interrupted get a mark. */}
      {status !== 'success' && (
        <span className="jx-runMonitor-status" data-status={status}>
          <SubagentStatus tool={tool} isStreaming={isStreaming} />
        </span>
      )}
    </button>
  );
}

function StopButton({ label, onStop }: { label: string; onStop: () => Promise<void> }) {
  const [stopping, setStopping] = useState(false);
  const stop = async () => {
    setStopping(true);
    try {
      await onStop();
    } catch (error) {
      message.error(t('停止失败：{reason}', { reason: error instanceof Error ? error.message : String(error) }));
    } finally {
      setStopping(false);
    }
  };
  return (
    <Tooltip title={t('停止')}>
      <button type="button" className="jx-runMonitor-stop" aria-label={label} disabled={stopping} onClick={() => void stop()}>
        {stopping ? <LoadingOutlined /> : <span className="jx-runMonitor-stopGlyph" aria-hidden />}
      </button>
    </Tooltip>
  );
}

function CommandRow({ task, onStop }: { task: CommandTaskBrief; onStop: () => Promise<void> }) {
  const started = parseServerTime(task.created_at);
  return (
    <div className="jx-runMonitor-row" title={task.command}>
      <span className="jx-runMonitor-lead jx-runMonitor-glyph"><CodeOutlined /></span>
      <span className="jx-runMonitor-name jx-runMonitor-code">{task.command}</span>
      {Number.isFinite(started) && <ElapsedTimer startTs={started} className="jx-runMonitor-meta" />}
      <StopButton label={t('停止后台命令')} onStop={onStop} />
    </div>
  );
}

function JobRow({ job, onStop }: { job: JobBrief; onStop: () => Promise<void> }) {
  const { settled, total } = job.stats;
  return (
    <div className="jx-runMonitor-row" title={job.name}>
      <span className="jx-runMonitor-lead jx-runMonitor-glyph"><UnorderedListOutlined /></span>
      <span className="jx-runMonitor-name">{job.name}</span>
      {total > 0 && <span className="jx-runMonitor-meta">{settled}/{total}</span>}
      <StopButton label={t('停止批量作业')} onStop={onStop} />
    </div>
  );
}

function BackgroundTasksCard({ chatId }: { chatId: string }) {
  const { commands, jobs, cancelCommand, cancelJob } = useBackgroundTasks(chatId);
  // Only what is still running: the card leaves once every task has ended.
  const liveCommands = commands.filter(isLiveCommand);
  const liveJobs = jobs.filter(isLiveJob);
  const running = liveCommands.length + liveJobs.length;
  if (!running) return null;
  return (
    <MonitorCard title={t('后台任务')} summary={t('{n} 运行中', { n: running })}>
      {liveJobs.map((job) => <JobRow key={job.job_id} job={job} onStop={() => cancelJob(job.job_id)} />)}
      {liveCommands.map((task) => <CommandRow key={task.task_id} task={task} onStop={() => cancelCommand(task.task_id)} />)}
    </MonitorCard>
  );
}

const capabilityKindLabel = (kind: 'skill' | 'plugin' | 'connector') => (
  kind === 'skill' ? t('技能') : kind === 'plugin' ? t('插件') : t('连接器')
);

/**
 * Skills, plugins and connectors bound to the latest turn: the ones the user
 * picked in the composer, then the ones the agent loaded or called.
 */
function CapabilityBindingCard({ messages }: { messages: ChatMessage[] }) {
  const resolver = useToolCapabilityResolver();
  const connectors = useCatalogStore((s) => s.catalog.mcp);
  // Messages change on every streamed token; finished tool calls keep their
  // object identity, so each one is resolved once per catalog/plugin change.
  const resolveTool = useMemo(() => cachePerTool(resolver), [resolver]);
  const items = useMemo(() => collectTurnCapabilities(messages, { resolveTool, connectors }), [messages, resolveTool, connectors]);
  if (!items.length) return null;
  return (
    <MonitorCard title={t('能力绑定')} summary={<span className="jx-runMonitor-num">{items.length}</span>}>
      {items.map((item) => {
        const kind = capabilityKindLabel(item.kind);
        return (
          <div
            key={`${item.kind}:${item.id}`}
            className="jx-runMonitor-row"
            title={item.explicit ? t('{kind}「{name}」：本轮手动指定', { kind, name: item.name }) : t('{kind}「{name}」：本轮由智能体调用', { kind, name: item.name })}
          >
            <span className="jx-runMonitor-lead"><ToolCapabilityIcon capability={item} size={20} /></span>
            <span className="jx-runMonitor-name">{item.name}</span>
            <span className="jx-runMonitor-meta">{item.explicit ? t('指定 · {kind}', { kind }) : kind}</span>
          </div>
        );
      })}
    </MonitorCard>
  );
}

function ContextCard({ toolCalls, toolFailed }: { toolCalls: number; toolFailed: number }) {
  const view = useContextUsageView();
  if (!view) return null;
  const { breakdown, window, pct, level } = view;
  return (
    <MonitorCard
      title={t('上下文')}
      defaultOpen={false}
      summary={<>
        <span className="jx-runMonitor-num">{pct}%</span>
        <span className="jx-runMonitor-mini" data-level={level} aria-hidden>
          <span style={{ width: `${Math.min(100, Math.max(pct, 2))}%` }} />
        </span>
      </>}
    >
      <div className="jx-runMonitor-kv">
        {CONTEXT_CATEGORIES.map((c) => {
          const value = breakdown[c.key] as number;
          if (!(value > 0)) return null;
          return (
            <div key={c.key} className="jx-runMonitor-kvRow">
              <span className="jx-runMonitor-dot" style={{ background: c.color }} />
              <span className="jx-runMonitor-kvLabel">{t(c.label)}</span>
              <span className="jx-runMonitor-num">{formatTokens(value)}</span>
            </div>
          );
        })}
        <div className="jx-runMonitor-kvRow jx-runMonitor-kvTotal">
          <span className="jx-runMonitor-kvLabel">{t('合计')}</span>
          <span className="jx-runMonitor-num">{formatTokens(breakdown.total)} / {formatTokens(window)}</span>
        </div>
        <div className="jx-runMonitor-kvRow">
          <span className="jx-runMonitor-kvLabel">{t('工具调用')}</span>
          <span className="jx-runMonitor-num">
            {toolCalls}
            {toolFailed > 0 && <span className="jx-runMonitor-failed"> · {t('失败 {n}', { n: toolFailed })}</span>}
          </span>
        </div>
      </div>
    </MonitorCard>
  );
}

const pathParts = (path: string) => path.split(/[/\\]/).filter(Boolean);

/**
 * The chat's project: its environment binding and its folder. A local project's
 * folder opens in Finder / Explorer; a cloud project's folder opens in My Space.
 */
function EnvironmentCard({ projectId }: { projectId: string }) {
  const info = useChatProject(projectId);
  const [editing, setEditing] = useState(false);
  const [opening, setOpening] = useState(false);
  if (!info) return null;
  const { project, environment, reloadEnvironment } = info;
  const local = project.kind === 'local';
  const canConfigure = project.permission === 'admin';
  const localPath = local ? project.local_path || '' : '';
  const localParts = pathParts(localPath);
  const folderName = local ? localParts[localParts.length - 1] || project.name : project.folder_name || project.name;
  const teamName = 'team_name' in project && typeof project.team_name === 'string' ? project.team_name : '';
  const folderPlace = local ? localParts[localParts.length - 2] || '' : teamName || t('我的空间');
  const environmentLabel = environment === 'custom' ? t('自定义项目环境') : environment === 'all' ? t('全部可用环境') : t('项目环境');
  const EnvironmentIcon = local ? LaptopOutlined : CloudOutlined;

  const openFolder = async () => {
    if (local) {
      if (localPath) window.location.href = '/__desktop/open-path?path=' + encodeURIComponent(localPath);
      return;
    }
    setOpening(true);
    try {
      const { space, path } = await projectSpaceLocation(project);
      useMySpaceStore.getState().openSpaceFolder(space, path);
    } catch (error) {
      message.error(t('无法打开项目文件夹：{reason}', { reason: error instanceof Error ? error.message : String(error) }));
    } finally {
      setOpening(false);
    }
  };

  return (
    <MonitorCard title={t('环境')}>
      {/* Only the gear opens the settings; the row itself just reports the binding. */}
      <div className="jx-runMonitor-row">
        <span className="jx-runMonitor-lead jx-runMonitor-glyph"><EnvironmentIcon /></span>
        <span className="jx-runMonitor-name">{environmentLabel}</span>
        {canConfigure && (
          <Tooltip title={t('项目环境设置')}>
            <button type="button" className="jx-runMonitor-stop jx-runMonitor-gear" aria-label={t('项目环境设置')} onClick={() => setEditing(true)}>
              <SettingOutlined />
            </button>
          </Tooltip>
        )}
      </div>
      {(!local || localPath) && (
        <button
          type="button"
          className="jx-runMonitor-row"
          disabled={opening}
          onClick={() => void openFolder()}
          title={local ? t('在访达 / 文件管理器中打开项目文件夹：{path}', { path: localPath }) : t('在我的空间中打开项目文件夹')}
        >
          <span className="jx-runMonitor-lead jx-runMonitor-glyph">{opening ? <LoadingOutlined /> : <FolderOutlined />}</span>
          <span className="jx-runMonitor-name">{folderName}</span>
          {folderPlace && <span className="jx-runMonitor-meta jx-runMonitor-place">{folderPlace}</span>}
        </button>
      )}
      {editing && (
        <ProjectEnvironmentModal projectId={projectId} open onClose={() => { setEditing(false); reloadEnvironment(); }} />
      )}
    </MonitorCard>
  );
}

/**
 * Run monitor inside the conversation pane, right of the messages: one card per
 * concern (scheduled task runs, project environment, the latest turn's skills / plugins /
 * connectors, context, sub-agents, side chats, output and input files,
 * background tasks).
 * Cards with nothing to show stay hidden. Rows open their sub-agent session or
 * file in the canvas; the rail hides when the pane is too narrow for both.
 */
export function RunMonitorRail() {
  const chatId = useChatStore((s) => s.currentChatId);
  const projectId = useChatStore((s) => (s.currentChatId ? s.store.chats[s.currentChatId]?.projectId : undefined));
  const messages = useChatStore((s) => (s.currentChatId ? s.store.chats[s.currentChatId]?.messages : undefined));
  const automationTaskId = useChatStore((s) => (s.currentChatId ? s.store.chats[s.currentChatId]?.automationTaskId : undefined));
  const activeTabId = useCanvasStore((s) => (s.isOpen ? s.activeTabId : null));

  const subagents = useMemo(() => collectSubagents(messages), [messages]);
  const files = useMemo(() => collectFiles(messages, chatId || undefined), [messages, chatId]);
  const toolStats = useMemo(() => countToolCalls(messages), [messages]);
  const reducedMotion = useReducedMotion();

  if (!chatId || !messages?.length) return null;

  // Slides in from the right while the conversation makes room (RunMonitorRail.css);
  // the parent's AnimatePresence keeps it mounted for the exit.
  const offset = reducedMotion ? 0 : 24;
  return (
    <motion.aside
      className="jx-runMonitor"
      aria-label={t('运行监控')}
      initial={{ opacity: 0, x: offset }}
      animate={{ opacity: 1, x: 0, transition: { duration: DUR.slow, ease: EASE.brandOut } }}
      exit={{ opacity: 0, x: offset, transition: { duration: DUR.normal * 0.7, ease: EASE.exit } }}
    >
      {automationTaskId && <ScheduledTaskCard key={automationTaskId} taskId={automationTaskId} chatId={chatId} />}

      {projectId && <EnvironmentCard key={projectId} projectId={projectId} />}

      <CapabilityBindingCard messages={messages} />

      <ContextCard toolCalls={toolStats.calls} toolFailed={toolStats.failed} />

      {subagents.length > 0 && (
        <MonitorCard title={t('子智能体')}>
          {subagents.map((item) => (
            <SubagentRow
              key={`${item.messageUid}:${item.tool.id}`}
              item={item}
              chatId={chatId}
              active={activeTabId === subagentTabId({ chatId, messageUid: item.messageUid, toolId: item.tool.id! })}
            />
          ))}
        </MonitorCard>
      )}

      <SideChatCard chatId={chatId} activeTabId={activeTabId} />

      {files.output.length > 0 && (
        <MonitorCard title={t('产出文件')}>
          {[...files.output].reverse().map((file) => (
            <MonitorFileRow key={file.file_id} file={file} active={activeTabId === fileTabId(file)} />
          ))}
        </MonitorCard>
      )}

      {files.input.length > 0 && (
        <MonitorCard title={t('输入文件')}>
          {files.input.map((file) => (
            <MonitorFileRow key={file.file_id} file={file} active={activeTabId === fileTabId(file)} />
          ))}
        </MonitorCard>
      )}

      <BackgroundTasksCard chatId={chatId} />
    </motion.aside>
  );
}

import { useMemo, useState } from 'react';
import { CloudOutlined, CodeOutlined, FolderOutlined, LaptopOutlined, LoadingOutlined, SettingOutlined, UnorderedListOutlined } from '@ant-design/icons';
import { Modal, Tooltip, message } from 'antd';
import { motion, useReducedMotion } from 'motion/react';
import { t } from '../../i18n';
import { useChatStore } from '../../stores/chatStore';
import { fileTabId, subagentTabId, useCanvasStore, type CanvasArtifact } from '../../stores/canvasStore';
import { useSubagentIdentity } from '../../hooks/useSubagentIdentity';
import { subagentStatus } from '../../utils/subagentView';
import { formatClock } from '../../utils/elapsed';
import { formatTokens } from '../../utils/contextUsage';
import { parseServerTime } from '../../utils/date';
import { DUR, EASE } from '../../utils/motionTokens';
import type { ChatMessage, CommandTaskBrief, JobBrief } from '../../types';
import { AgentIcon } from '../agent/AgentIcon';
import { ElapsedTimer } from '../common';
import { useContextUsageView } from '../chat/useContextUsageView';
import { DeliveryFileIcon } from '../chat/DeliveryFileIcon';
import { SubagentStatus } from '../tool/SubagentCallRow';
import { openSubagentTab } from '../tool/openSubagentTab';
import { ToolCapabilityIcon } from '../tool/ToolCapabilityIcon';
import { useToolCapabilityResolver } from '../../hooks/useToolCapability';
import { useCatalogStore } from '../../stores/catalogStore';
import { MonitorCard } from './MonitorCard';
import { SideChatCard } from './SideChatCard';
import { cachePerTool, collectFiles, collectSubagents, collectSessionCapabilities, countToolCalls, type MonitorSubagent } from './runMonitorData';
import { isLiveCommand, isLiveJob, useBackgroundTasks } from './useBackgroundTasks';
import { useChatProject } from './useChatProject';
import ProjectAbilityPane from '../projects/ProjectAbilityPane';
import { projectSpaceLocation } from '../projects/projectFolderLocation';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import '../chat/DeliveredFiles.css';
import './RunMonitorRail.css';
import { CONTEXT_CATEGORIES } from '../../constants/chat';

function MonitorFileRow({ file, active }: { file: CanvasArtifact; active: boolean }) {
  const openCanvas = useCanvasStore((s) => s.openCanvas);
  const ext = file.name.includes('.') ? file.name.split('.').pop()?.toUpperCase() : '';
  return (
    <button type="button" className="jx-runMonitor-row" data-active={active || undefined} title={file.name}
      onClick={() => openCanvas(file)} aria-label={t('预览文件：{name}', { name: file.name })}>
      <span className="jx-runMonitor-lead"><DeliveryFileIcon name={file.name} size={20} /></span>
      <span className="jx-runMonitor-name">{file.name}</span>
      {ext && <span className="jx-runMonitor-meta">{ext}</span>}
    </button>
  );
}

function SubagentRow({ item, chatId, active }: { item: MonitorSubagent; chatId: string; active: boolean }) {
  const { tool, messageUid, isStreaming } = item;
  const agent = useSubagentIdentity(tool);
  const status = subagentStatus(tool, isStreaming);
  return (
    <button type="button" className="jx-runMonitor-row" data-active={active || undefined}
      onClick={() => openSubagentTab(tool, agent, { chatId, messageUid })}
      aria-label={t('查看智能体「{name}」的执行过程', { name: agent.name })}>
      <span className="jx-runMonitor-lead"><AgentIcon agent={agent} size={20} /></span>
      <span className="jx-runMonitor-name">{agent.name}</span>
      {status === 'running' && tool.timestamp ? <ElapsedTimer startTs={tool.timestamp} className="jx-runMonitor-meta" />
        : (tool.durationMs ?? 0) >= 1000 && <span className="jx-runMonitor-meta">{formatClock(tool.durationMs! / 1000)}</span>}
      {status !== 'success' && <span className="jx-runMonitor-status" data-status={status}><SubagentStatus tool={tool} isStreaming={isStreaming} /></span>}
    </button>
  );
}

function StopButton({ label, onStop }: { label: string; onStop: () => Promise<void> }) {
  const [stopping, setStopping] = useState(false);
  const stop = async () => {
    setStopping(true);
    try { await onStop(); } catch (err) { message.error(t('停止失败：{reason}', { reason: err instanceof Error ? err.message : String(err) })); }
    finally { setStopping(false); }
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

function CapabilityBindingCard({ messages }: { messages: ChatMessage[] }) {
  const resolver = useToolCapabilityResolver();
  const connectors = useCatalogStore((s) => s.catalog.mcp);
  const resolveTool = useMemo(() => cachePerTool(resolver), [resolver]);
  const items = useMemo(() => collectSessionCapabilities(messages, { resolveTool, connectors }), [messages, resolveTool, connectors]);
  if (!items.length) return null;
  return (
    <MonitorCard title={t('能力绑定')} summary={<span className="jx-runMonitor-num">{items.length}</span>}>
      {items.map((item) => {
        const kind = item.kind === 'skill' ? t('技能') : item.kind === 'plugin' ? t('插件') : t('连接器');
        return (
          <div key={`${item.kind}:${item.id}`} className="jx-runMonitor-row"
            title={item.explicit ? t('{kind}「{name}」：本会话中手动指定', { kind, name: item.name }) : t('{kind}「{name}」：本会话中由智能体调用', { kind, name: item.name })}>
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
  const { breakdown, window, pct, level, note } = view;
  return (
    <MonitorCard
      title={t('上下文')}
      defaultOpen={false}
      summary={pct === null ? (
        // No configured window: show what is used, never a guessed share.
        <span className="jx-runMonitor-num" title={t(note)}>{formatTokens(breakdown.total)}</span>
      ) : <>
        <span className="jx-runMonitor-num">{pct}%</span>
        <span className="jx-runMonitor-mini" data-level={level ?? undefined} aria-hidden>
          <span style={{ width: `${Math.min(100, Math.max(pct, 2))}%` }} />
        </span>
      </>}
    >
      <div className="jx-runMonitor-kv">
        {CONTEXT_CATEGORIES.map((c) => {
          const val = breakdown[c.key] as number;
          return val > 0 ? (
            <div key={c.key} className="jx-runMonitor-kvRow">
              <span className="jx-runMonitor-dot" style={{ background: c.color }} />
              <span className="jx-runMonitor-kvLabel">{t(c.label)}</span>
              <span className="jx-runMonitor-num">{formatTokens(val)}</span>
            </div>
          ) : null;
        })}
        <div className="jx-runMonitor-kvRow jx-runMonitor-kvTotal">
          <span className="jx-runMonitor-kvLabel">{t('合计')}</span>
          <span className="jx-runMonitor-num">{window === null ? formatTokens(breakdown.total) : `${formatTokens(breakdown.total)} / ${formatTokens(window)}`}</span>
        </div>
        <div className="jx-runMonitor-kvRow">
          <span className="jx-runMonitor-kvLabel">{t('工具调用')}</span>
          <span className="jx-runMonitor-num">{toolCalls}{toolFailed > 0 && <span className="jx-runMonitor-failed"> · {t('失败 {n}', { n: toolFailed })}</span>}</span>
        </div>
      </div>
    </MonitorCard>
  );
}

function EnvironmentCard({ projectId }: { projectId: string }) {
  const info = useChatProject(projectId);
  const [editing, setEditing] = useState(false);
  const [opening, setOpening] = useState(false);
  if (!info) return null;
  const { project, environment, reloadEnvironment } = info;
  const local = project.kind === 'local';
  const localPath = local ? project.local_path || '' : '';
  const localParts = localPath.split(/[/\\]/).filter(Boolean);
  const folderName = local ? localParts[localParts.length - 1] || project.name : project.folder_name || project.name;
  const teamName = 'team_name' in project && typeof project.team_name === 'string' ? project.team_name : '';
  const folderPlace = local ? localParts[localParts.length - 2] || '' : teamName || t('我的空间');
  const envLabel = environment === 'custom' ? t('自定义项目环境') : environment === 'all' ? t('全部可用环境') : t('项目环境');
  const EnvironmentIcon = local ? LaptopOutlined : CloudOutlined;

  const openFolder = async () => {
    if (local) { if (localPath) window.location.href = '/__desktop/open-path?path=' + encodeURIComponent(localPath); return; }
    setOpening(true);
    try {
      const { space, path } = await projectSpaceLocation(project);
      useMySpaceStore.getState().openSpaceFolder(space, path);
    } catch (err) {
      message.error(t('无法打开项目文件夹：{reason}', { reason: err instanceof Error ? err.message : String(err) }));
    } finally { setOpening(false); }
  };

  return (
    <MonitorCard title={t('环境')}>
      <div className="jx-runMonitor-row">
        <span className="jx-runMonitor-lead jx-runMonitor-glyph"><EnvironmentIcon /></span>
        <span className="jx-runMonitor-name">{envLabel}</span>
        {project.permission === 'admin' && (
          <Tooltip title={t('项目环境设置')}>
            <button type="button" className="jx-runMonitor-stop jx-runMonitor-gear" aria-label={t('项目环境设置')} onClick={() => setEditing(true)}><SettingOutlined /></button>
          </Tooltip>
        )}
      </div>
      {(!local || localPath) && (
        <button type="button" className="jx-runMonitor-row" disabled={opening} onClick={() => void openFolder()}
          title={local ? t('在访达 / 文件管理器中打开项目文件夹：{path}', { path: localPath }) : t('在我的空间中打开项目文件夹')}>
          <span className="jx-runMonitor-lead jx-runMonitor-glyph">{opening ? <LoadingOutlined /> : <FolderOutlined />}</span>
          <span className="jx-runMonitor-name">{folderName}</span>
          {folderPlace && <span className="jx-runMonitor-meta jx-runMonitor-place">{folderPlace}</span>}
        </button>
      )}
      {editing && (
        <Modal title={t('项目可用能力')} open onCancel={() => { setEditing(false); reloadEnvironment(); }} footer={null} width={480} centered destroyOnHidden>
          <ProjectAbilityPane projectId={projectId} onSaved={() => { setEditing(false); reloadEnvironment(); }} />
        </Modal>
      )}
    </MonitorCard>
  );
}

export function RunMonitorRail() {
  const chatId = useChatStore((s) => s.currentChatId);
  const projectId = useChatStore((s) => (s.currentChatId ? s.store.chats[s.currentChatId]?.projectId : undefined));
  const messages = useChatStore((s) => (s.currentChatId ? s.store.chats[s.currentChatId]?.messages : undefined));
  const activeTabId = useCanvasStore((s) => (s.isOpen ? s.activeTabId : null));
  const subagents = useMemo(() => collectSubagents(messages), [messages]);
  const files = useMemo(() => collectFiles(messages, chatId || undefined), [messages, chatId]);
  const toolStats = useMemo(() => countToolCalls(messages), [messages]);
  const reducedMotion = useReducedMotion();

  if (!chatId || !messages?.length) return null;
  const offset = reducedMotion ? 0 : 24;
  return (
    <motion.aside className="jx-runMonitor" aria-label={t('运行监控')} initial={{ opacity: 0, x: offset }}
      animate={{ opacity: 1, x: 0, transition: { duration: DUR.slow, ease: EASE.brandOut } }}
      exit={{ opacity: 0, x: offset, transition: { duration: DUR.normal * 0.7, ease: EASE.exit } }}>
      {projectId && <EnvironmentCard key={projectId} projectId={projectId} />}
      <CapabilityBindingCard messages={messages} />
      <ContextCard toolCalls={toolStats.calls} toolFailed={toolStats.failed} />
      {subagents.length > 0 && (
        <MonitorCard title={t('子智能体')}>
          {subagents.map((item) => (
            <SubagentRow key={`${item.messageUid}:${item.tool.id}`} item={item} chatId={chatId}
              active={activeTabId === subagentTabId({ chatId, messageUid: item.messageUid, toolId: item.tool.id! })} />
          ))}
        </MonitorCard>
      )}
      <SideChatCard chatId={chatId} activeTabId={activeTabId} />
      {files.input.length > 0 && (
        <MonitorCard title={t('输入文件')}>
          {files.input.map((file) => <MonitorFileRow key={file.file_id} file={file} active={activeTabId === fileTabId(file)} />)}
        </MonitorCard>
      )}
      {files.output.length > 0 && (
        <MonitorCard title={t('产出文件')}>
          {[...files.output].reverse().map((file) => <MonitorFileRow key={file.file_id} file={file} active={activeTabId === fileTabId(file)} />)}
        </MonitorCard>
      )}
      <BackgroundTasksCard chatId={chatId} />
    </motion.aside>
  );
}

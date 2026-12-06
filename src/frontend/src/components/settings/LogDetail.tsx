import { useState, type ReactNode } from 'react';
import { Button, Spin } from 'antd';
import { ChevronRight, X } from 'lucide-react';
import type { MySkillLogItem, MySubagentLogDetail, MyToolLogItem } from '../../api';
import { t } from '../../i18n';
import { formatDateTime } from '../../utils/date';
import { IconButton } from '../ui';
import { durationText, invocationText, sourceText, statusText } from './logText';

export type LogDetailData =
  | { kind: 'tools'; data: MyToolLogItem }
  | { kind: 'skills'; data: MySkillLogItem }
  | { kind: 'subagents'; data: MySubagentLogDetail };

type Fact = [string, ReactNode];
const joined = (...parts: Array<string | null | undefined | false>) => parts.filter(Boolean).join(t('，'));

function Facts({ items }: { items: Fact[] }) {
  return <dl>{items.filter(([, value]) => value !== null && value !== undefined && value !== '').map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}

function Output({ title, value, truncated }: { title: string; value: unknown; truncated?: boolean }) {
  const text = typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value, null, 2);
  if (!text) return null;
  return <><h3>{title}{truncated && t('（已截断）')}</h3><pre>{text}</pre></>;
}

function toolFacts(log: MyToolLogItem): Fact[] {
  return [
    [t('时间'), log.created_at && formatDateTime(log.created_at)], [t('状态'), statusText(log.status)], [t('用时'), durationText(log.duration_ms)],
    [t('对话'), log.session_title], [t('来源'), sourceText(log.source)], [t('工具名'), log.tool_name], [t('连接器'), log.mcp_server],
    [t('沙箱'), log.sandbox_id], [t('追踪编号'), log.trace_id],
  ];
}

function SkillBody({ log }: { log: MySkillLogItem }) {
  return <>
    <Facts items={[
      [t('对话'), log.session_title], [t('方式'), invocationText(log.invocation_type)], [t('脚本'), joined(log.script_name, log.script_language)],
      [t('用时'), joined(durationText(log.duration_ms), log.exit_code != null && t('退出码 {n}', { n: log.exit_code }))], [t('状态'), statusText(log.status)],
      [t('版本'), joined(log.skill_version, log.skill_source)], [t('技能 ID'), log.skill_id], [t('追踪编号'), log.trace_id],
    ]} />
    <Output title={t('参数')} value={log.script_args} />
    <Output title={t('标准输入')} value={log.script_stdin} />
    <Output title={t('输出')} value={log.script_stdout} truncated={log.output_truncated} />
    <Output title={t('错误输出')} value={log.script_stderr} />
  </>;
}

/** 智能体内部的一次调用：点开看输入输出 */
function InnerCall({ title, duration, value }: { title: string; duration?: number | null; value?: unknown }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button type="text" size="small" className="jx-logStep" aria-expanded={open} onClick={() => setOpen(!open)}>
      <span>{title}</span><small>{durationText(duration)}</small><ChevronRight /></Button>
    {open && <pre>{JSON.stringify(value, null, 2)}</pre>}
  </>;
}

function SubagentBody({ log }: { log: MySubagentLogDetail }) {
  const usage = log.token_usage;
  return <>
    <Output title={t('输入')} value={log.input_messages} />
    <Output title={t('输出')} value={log.output_content} />
    {(log.child_steps.length > 0 || log.tool_calls.length > 0 || log.skill_calls.length > 0) && <h3>{t('执行步骤')}</h3>}
    {log.child_steps.map(step => <InnerCall key={step.id} title={step.step_title || step.subagent_name} duration={step.duration_ms}
      value={{ status: step.status, output: step.output_content }} />)}
    {log.tool_calls.map(call => <InnerCall key={call.id} title={call.tool_display_name || call.tool_name} duration={call.duration_ms}
      value={{ status: call.status, args: call.tool_args, result: call.tool_result }} />)}
    {log.skill_calls.map(call => <InnerCall key={call.id} title={joined(call.skill_name || call.skill_id, call.script_name)} duration={call.duration_ms}
      value={{ status: call.status, args: call.script_args, output: call.script_stdout }} />)}
    <h3>{t('用量')}</h3>
    <Facts items={[
      [t('用时'), durationText(log.duration_ms)], [t('状态'), statusText(log.status)], [t('工具'), t('{n} 次', { n: log.tool_calls_count ?? 0 })],
      [t('技能'), t('{n} 次', { n: log.skill_calls_count ?? 0 })], [t('模型'), joined(log.model, usage?.llm_call_count ? t('{n} 次', { n: usage.llm_call_count }) : '')],
      [t('输入'), usage?.prompt_tokens && `${usage.prompt_tokens.toLocaleString()} Token`],
      [t('输出'), usage?.completion_tokens && `${usage.completion_tokens.toLocaleString()} Token`],
      [t('对话'), log.session_title], [t('类型'), log.subagent_type], [t('计划编号'), log.plan_id], [t('追踪编号'), log.trace_id],
    ]} />
  </>;
}

/** 一条日志的详情，显示在列表右侧。 */
export function LogDetail({ detail, onClose }: { detail: LogDetailData | null; onClose: () => void }) {
  if (!detail) return <aside className="jx-logDetail"><Spin /></aside>;
  const title = detail.kind === 'tools' ? detail.data.tool_display_name || detail.data.tool_name
    : detail.kind === 'skills' ? detail.data.skill_name || detail.data.skill_id : detail.data.subagent_name;
  return <aside className="jx-logDetail" aria-label={title}>
    <header><h2>{title}</h2><IconButton label={t('关闭')} icon={<X />} onClick={onClose} /></header>
    {detail.data.error_message && <p className="jx-setError">{detail.data.error_message}</p>}
    {detail.kind === 'tools' && <><Facts items={toolFacts(detail.data)} />
      <Output title={t('输入')} value={detail.data.tool_args} /><Output title={t('输出')} value={detail.data.tool_result} truncated={detail.data.result_truncated} /></>}
    {detail.kind === 'skills' && <SkillBody log={detail.data} />}
    {detail.kind === 'subagents' && <SubagentBody log={detail.data} />}
  </aside>;
}

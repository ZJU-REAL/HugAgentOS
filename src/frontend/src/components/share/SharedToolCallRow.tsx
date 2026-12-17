import { t } from '../../i18n';
// constants, not toolMeta: the public share page loads no plugin registry or stores.
import { stripMcpToolPrefix } from '../../utils/toolNames';
import type { SharedToolCall } from './shareTypes';
import { TOOL_NAME_OVERRIDES } from '../../constants/tools';

function pretty(value: unknown): string {
  if (value === undefined || value === null || value === '') return '';
  if (typeof value === 'string') {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      return value;
    }
  }
  return JSON.stringify(value, null, 2);
}

function durationLabel(ms?: number): string {
  if (typeof ms !== 'number' || ms < 0) return '';
  if (ms < 1000) return t('{n} 毫秒', { n: Math.round(ms) });
  return t('{n} 秒', { n: (ms / 1000).toFixed(1) });
}

const STATUS_LABELS: Record<string, string> = {
  error: '失败',
  interrupted: '已中断',
};

/** One tool call on the share page: a single line that expands to its full input and output. */
export function SharedToolCallRow({ call }: { call: SharedToolCall }) {
  const name = stripMcpToolPrefix(call.tool_name || t('工具调用'));
  const display = call.tool_display_name && !call.tool_display_name.startsWith('mcp__')
    ? call.tool_display_name
    : undefined;
  const title = call.subagent_name || display || TOOL_NAME_OVERRIDES[name] || name;
  const input = pretty(call.tool_args);
  const output = pretty(call.result);
  const status = call.status ? STATUS_LABELS[call.status] : undefined;
  const steps = (call.sub_steps || []).filter((step) => step.kind === 'tool' && step.name);
  return (
    <details className="jx-shareTool" data-status={call.status || undefined}>
      <summary className="jx-shareToolSummary">
        <span className="jx-shareToolName">{title}</span>
        {status && <span className="jx-shareToolStatus">{t(status)}</span>}
        {durationLabel(call.duration_ms) && (
          <span className="jx-shareToolDuration">{durationLabel(call.duration_ms)}</span>
        )}
      </summary>
      <div className="jx-shareToolBody">
        {input && (
          <section>
            <div className="jx-shareToolLabel">{t('输入')}</div>
            <pre className="jx-shareToolCode">{input}</pre>
          </section>
        )}
        {steps.length > 0 && (
          <section>
            <div className="jx-shareToolLabel">{t('子任务调用了 {n} 个工具', { n: steps.length })}</div>
            <ul className="jx-shareToolSteps">
              {steps.map((step, index) => (
                <li key={index}>{step.displayName || stripMcpToolPrefix(step.name || '')}</li>
              ))}
            </ul>
          </section>
        )}
        <section>
          <div className="jx-shareToolLabel">{t('输出')}</div>
          {output
            ? <pre className="jx-shareToolCode">{output}</pre>
            : <div className="jx-shareToolEmpty">{t('没有输出')}</div>}
        </section>
      </div>
    </details>
  );
}

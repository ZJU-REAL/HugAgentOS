import { t } from '../../i18n';

const STATUS: Record<string, string> = { running: t('运行中'), success: t('成功'), failed: t('失败'), timeout: t('超时'), cancelled: t('已取消') };
const SOURCE: Record<string, string> = { main_agent: t('主智能体'), subagent: t('智能体'), skill: t('技能'), automation: t('自动化') };
const INVOCATION: Record<string, string> = { view: t('查看'), run_script: t('运行脚本'), auto_load: t('自动加载') };

export const isFailure = (status: string) => status === 'failed' || status === 'timeout';
export const statusText = (status: string) => STATUS[status] ?? status;
export const sourceText = (source?: string | null) => source ? SOURCE[source] ?? source : '';
export const invocationText = (type?: string | null) => type ? INVOCATION[type] ?? type : '';
export function durationText(ms?: number | null): string {
  if (ms == null) return '';
  return ms < 1000 ? t('{n} 毫秒', { n: Math.round(ms) }) : t('{n} 秒', { n: (ms / 1000).toFixed(1) });
}

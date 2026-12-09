import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Segmented, Select, Table, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  getMySkillLog, getMySkillLogs, getMySubagentLog, getMySubagentLogs, getMyToolLog, getMyToolLogs, getMyUsage, getMyUsageSummary,
  type MyLogPage, type MySkillLogItem, type MySubagentLogItem, type MyToolLogItem, type MyUsageItem, type MyUsageSummaryItem,
} from '../../api';
import { t } from '../../i18n';
import { formatListTime } from '../../utils/listTime';
import { Blank, BrandLogo, Page, modelBrand } from '../ui';
import { LogDetail, type LogDetailData } from './LogDetail';
import { durationText, invocationText, isFailure, sourceText, statusText } from './logText';

type LogKind = 'tools' | 'skills' | 'subagents' | 'usage';
type CallLog = MyToolLogItem | MySkillLogItem | MySubagentLogItem;
type LogRow = CallLog | MyUsageItem;

const PAGE_SIZE = 20;
const LISTS: Record<LogKind, (query: Parameters<typeof getMyToolLogs>[0]) => Promise<MyLogPage<LogRow>>> = {
  tools: getMyToolLogs, skills: getMySkillLogs, subagents: getMySubagentLogs, usage: getMyUsage,
};
const place = (row: LogRow) => row.origin === 'local' ? t('本机') : t('云端');
const isCall = (row: LogRow): row is CallLog => 'id' in row;
const numeric = { align: 'right' as const };
const tokens = (value: number) => value.toLocaleString();

function callColumns(kind: Exclude<LogKind, 'usage'>): ColumnsType<LogRow> {
  const call = (render: (row: CallLog) => ReactNode) => (_: unknown, row: LogRow) => isCall(row) ? render(row) : null;
  const name = (row: CallLog) => 'tool_name' in row ? row.tool_display_name || row.tool_name : 'skill_id' in row ? row.skill_name || row.skill_id : row.subagent_name;
  const extra: Record<typeof kind, ColumnsType<LogRow>> = {
    tools: [{ title: t('来源'), width: 140, render: call(row => [sourceText('source' in row ? row.source : ''), place(row)].filter(Boolean).join(t('，'))) }],
    skills: [{ title: t('方式'), width: 110, render: call(row => 'invocation_type' in row && invocationText(row.invocation_type)) },
      { title: t('运行端'), width: 80, render: call(place) }],
    subagents: [{ title: t('运行端'), width: 80, render: call(place) }],
  };
  return [
    { title: { tools: t('工具'), skills: t('技能'), subagents: t('智能体') }[kind], width: 150, ellipsis: true, render: call(name) },
    { title: t('对话'), dataIndex: 'session_title', ellipsis: true },
    ...extra[kind],
    { title: t('状态'), width: 72, render: call(row => row.status === 'success' ? null : <span className={isFailure(row.status) ? 'jx-setError' : ''}>{statusText(row.status)}</span>) },
    { title: t('用时'), width: 92, ...numeric, render: call(row => durationText(row.duration_ms)) },
    { title: t('时间'), width: 80, ...numeric, render: call(row => formatListTime(row.created_at)) },
  ];
}

const usageColumns: ColumnsType<LogRow> = [
  { title: t('对话'), dataIndex: 'session_title', ellipsis: true },
  { title: t('模型'), dataIndex: 'model', width: 150, ellipsis: true },
  { title: t('输入'), dataIndex: 'prompt_tokens', width: 88, ...numeric, render: tokens },
  { title: t('输出'), dataIndex: 'completion_tokens', width: 88, ...numeric, render: tokens },
  { title: t('合计 Token'), dataIndex: 'total_tokens', width: 110, ...numeric, render: tokens },
  { title: t('时间'), dataIndex: 'created_at', width: 80, ...numeric, render: (value: string) => formatListTime(value) },
];

function UsageBars({ items }: { items: MyUsageSummaryItem[] }) {
  const max = Math.max(1, ...items.map(item => item.total_tokens));
  return <ul className="jx-usageBars">{items.map(item => <li key={`${item.origin}-${item.group_key}`}>
    <BrandLogo name={modelBrand(item.group_key)} />
    <span title={item.group_key}>{item.group_key}{item.origin === 'local' && `${t('，')}${t('本机')}`}</span>
    <i><b style={{ width: `${item.total_tokens / max * 100}%` }} /></i>
    <span>{tokens(item.total_tokens)}</span><small>{t('{n} 次', { n: tokens(item.total_requests) })}</small>
  </li>)}</ul>;
}

/** 社区版的「我的日志」：只有自己的调用记录，点一行在右侧看详情。 */
export function MyLogsPanel() {
  const [kind, setKind] = useState<LogKind>('tools');
  const [page, setPage] = useState(1);
  const [failedOnly, setFailedOnly] = useState(false);
  const [days, setDays] = useState(7);
  const [rows, setRows] = useState<LogRow[]>([]);
  const [total, setTotal] = useState(0);
  const [summary, setSummary] = useState<MyUsageSummaryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [openId, setOpenId] = useState('');
  const [detail, setDetail] = useState<LogDetailData | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    const usage = kind === 'usage';
    const dateFrom = usage && days ? new Date(Date.now() - days * 86_400_000).toISOString() : undefined;
    try {
      const [response, nextSummary] = await Promise.all([
        LISTS[kind]({ page, pageSize: PAGE_SIZE, dateFrom, status: failedOnly && !usage ? 'failed' : undefined }),
        usage ? getMyUsageSummary('model', dateFrom) : [],
      ]);
      setRows(response.items);
      setTotal(response.pagination.total_items);
      setSummary(nextSummary);
      setFailed(false);
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, [days, failedOnly, kind, page]);
  useEffect(() => { void load(); }, [load]);

  const close = () => { setOpenId(''); setDetail(null); };
  const open = async (row: LogRow) => {
    if (!isCall(row) || kind === 'usage') return;
    setOpenId(row.id);
    setDetail(null);
    try {
      if (kind === 'tools') setDetail({ kind, data: await getMyToolLog(row.id, row.origin) });
      else if (kind === 'skills') setDetail({ kind, data: await getMySkillLog(row.id, row.origin) });
      else setDetail({ kind, data: await getMySubagentLog(row.id, row.origin) });
    } catch (error) {
      message.error(t('加载日志详情失败：{msg}', { msg: (error as Error).message }));
      close();
    }
  };

  const tabs = <Segmented<LogKind> value={kind} onChange={value => { setKind(value); setPage(1); setRows([]); close(); }} options={[
    { value: 'tools', label: t('工具') }, { value: 'skills', label: t('技能') }, { value: 'subagents', label: t('智能体') }, { value: 'usage', label: t('模型用量') }]} />;
  const filter = kind === 'usage'
    ? <Select value={days} aria-label={t('时间范围')} onChange={value => { setDays(value); setPage(1); }}
      options={[{ value: 7, label: t('近 7 天') }, { value: 30, label: t('近 30 天') }, { value: 0, label: t('全部时间') }]} />
    : <Segmented value={failedOnly} onChange={value => { setFailedOnly(value); setPage(1); close(); }}
      options={[{ value: false, label: t('全部') }, { value: true, label: t('只看出错的') }]} />;
  return <div className={`jx-logs${openId ? ' has-detail' : ''}`}>
    <Page title={t('我的日志')} width={kind === 'usage' ? 'page' : 'full'} tabs={tabs} actions={filter}>
      {failed && <Blank error inline title={t('日志加载失败')} onRetry={() => void load()} />}
      {kind === 'usage' && summary.length > 0 && <UsageBars items={summary} />}
      {!failed && <Table<LogRow> rowKey={row => isCall(row) ? row.id : row.message_id} loading={loading} dataSource={rows}
        columns={kind === 'usage' ? usageColumns : callColumns(kind)} scroll={{ x: 620 }} locale={{ emptyText: t('暂无记录') }}
        rowClassName={row => isCall(row) ? `jx-logRow${row.id === openId ? ' is-on' : ''}` : ''}
        onRow={row => isCall(row) ? { tabIndex: 0, onClick: () => void open(row), onKeyDown: event => { if (event.key === 'Enter') void open(row); } } : {}}
        pagination={{ current: page, pageSize: PAGE_SIZE, total, simple: true, hideOnSinglePage: true, showSizeChanger: false, onChange: setPage }} />}
    </Page>
    {openId && <LogDetail detail={detail} onClose={close} />}
  </div>;
}

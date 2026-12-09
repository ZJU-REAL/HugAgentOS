import { useEffect, useState } from 'react';
import { Button, Select, Table } from 'antd';
import { RefreshCw } from 'lucide-react';
import { listAgentApiCalls, listAgentApiKeys, type AgentApiCall, type AgentApiCallPage, type AgentApiCallStatus } from '../../api/agentApi';
import { t } from '../../i18n';
import { formatDateTime } from '../../utils/date';
import { formatDayLabel } from '../../utils/listTime';
import { DetailError, LibraryFacts } from '../catalog/library';
import { CopyButton } from '../common/CopyButton';
import { useApiKeys } from '../common/useApiKeys';
import { IconButton } from '../ui';

// 正常完成的不写状态
const STATUS: Record<AgentApiCallStatus, string> = { running: t('运行中'), completed: t('已完成'), failed: t('失败'), cancelled: t('已取消'), needs_attention: t('待处理') };

export function AgentApiCalls({ agentId }: { agentId: string }) {
  const { keys } = useApiKeys(agentId, listAgentApiKeys);
  const [page, setPage] = useState(1);
  const [keyId, setKeyId] = useState('');
  const [status, setStatus] = useState<AgentApiCallStatus | ''>('');
  const [revision, setRevision] = useState(0);
  const query = JSON.stringify({ agentId, page, keyId, status, revision });
  const [result, setResult] = useState<{ query: string; data?: AgentApiCallPage; error?: string }>();
  const loading = result?.query !== query;
  const refresh = () => setRevision(value => value + 1);
  useEffect(() => {
    const controller = new AbortController();
    void listAgentApiCalls(agentId, { page, page_size: 10, key_id: keyId || undefined, status: status || undefined }, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult({ query, data }); })
      .catch((error: Error) => { if (!controller.signal.aborted) setResult({ query, error: error.message }); });
    return () => controller.abort();
  }, [agentId, page, keyId, status, query]);

  return <>
    <div className="jx-libLine">
      <Select size="small" aria-label={t('筛选密钥')} value={keyId} popupMatchSelectWidth={false} onChange={value => { setKeyId(value); setPage(1); }}
        options={[{ value: '', label: t('全部密钥') }, ...keys.map(key => ({ value: key.id, label: key.name }))]} />
      <Select size="small" aria-label={t('筛选状态')} value={status} popupMatchSelectWidth={false} onChange={value => { setStatus(value); setPage(1); }}
        options={[{ value: '' as const, label: t('全部状态') }, ...Object.entries(STATUS).map(([value, label]) => ({ value: value as AgentApiCallStatus, label }))]} />
      <IconButton label={t('刷新')} icon={<RefreshCw />} loading={loading} onClick={refresh} />
    </div>
    {!loading && result?.error ? <DetailError reason={result.error} onRetry={refresh} /> : <Table<AgentApiCall> rowKey="id" size="small" loading={loading} dataSource={result?.data?.items || []} scroll={{ x: 'max-content' }}
      pagination={{ current: page, pageSize: 10, total: result?.data?.pagination.total_items || 0, hideOnSinglePage: true, showSizeChanger: false, onChange: setPage }}
      locale={{ emptyText: t('暂无调用记录') }}
      expandable={{ expandRowByClick: true, showExpandColumn: false, expandedRowRender: call => <>
        <LibraryFacts items={[
          { label: t('错误'), value: [call.http_status && `HTTP ${call.http_status}`, call.error_code].filter(Boolean).join(t('，')) },
          { label: t('完成'), value: t('{time}，输入 {input}，输出 {output}', { time: formatDateTime(call.completed_at, '—'), input: call.prompt_tokens ?? 0, output: call.completion_tokens ?? 0 }) },
          { label: t('对话'), value: call.chat_id }, { label: t('运行'), value: call.run_id },
        ]} />
        <CopyButton size="small" text={call.id}>{t('复制调用编号')}</CopyButton>
      </> }}
      columns={[
        { title: t('时间'), dataIndex: 'created_at', render: value => formatDayLabel(value) },
        { title: t('密钥'), dataIndex: 'key_name' },
        { title: t('返回'), dataIndex: 'stream', render: value => (value ? t('流式') : t('一次返回')) },
        { title: t('用时'), dataIndex: 'duration_ms', render: value => (value == null ? '' : t('{n} 秒', { n: (value / 1000).toFixed(1) })) },
        { title: 'Token', dataIndex: 'total_tokens', render: value => value?.toLocaleString() ?? '' },
        { title: '', dataIndex: 'status', render: (value: AgentApiCallStatus) => value !== 'completed' && <Button type="link" size="small" className={value === 'failed' ? 'jx-libError' : 'jx-libMuted'}>{STATUS[value] || value}</Button> },
      ]} />}
  </>;
}

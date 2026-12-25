import { useRef, useState, useEffect } from 'react';
import { Button, Dropdown, Modal, Table, message, type MenuProps, Radio } from 'antd';
import { Check, ChevronDown, ChevronLeft, ChevronRight, CircleAlert, Columns3, Download, History, Plug, Plus, RefreshCw, Trash2, Upload } from 'lucide-react';
import { authFetch, getApiUrl } from '../../api';
import { t } from '../../i18n';
import { saveBlob } from '../../utils/download';
import { formatListTime } from '../../utils/listTime';
import { LoadError, SkeletonLines } from '../common/LoadState';
import { IconButton, MoreMenu, confirmDanger } from '../ui';
import { applicationRequest, type RecordRow, type Target } from './applicationApi';
import { ImportRecordsModal, NewTableModal } from './DataTableModals';
import { MCPManagementPanel } from './MCPManagementPanel';
import { formatMonthDayTime } from '../../utils/date';
import { useApplications } from './useApplications';
import { FIELD_TYPES } from '../../constants/workbench';
import { LOCAL_TARGET_HEADER } from '../../constants/routes';

const PAGE_SIZE = 20;
const cell = (value: unknown) => value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
const report = (error: unknown) => { message.error(error instanceof Error ? error.message : t('操作失败')); };
type Dialog = 'fields' | 'create' | 'import' | 'restore' | 'mcp';

/** Records of one table at a time. Everything done to the table or its application is in the menu beside its name. */
export function ApplicationDataPanel({ siteId, applicationId, target = 'cloud', onEdit, onChanged }: {
  siteId?: string; applicationId?: string; target?: Target;
  /** Asks the conversation that built the site to add a database. */
  onEdit?: () => void; onChanged?: () => void;
}) {
  const { available, apps, appId, setAppId, tableName, setTableName, selected, table,
    records, total, page, setPage, loading, error, reload } = useApplicationData(siteId, target, applicationId);
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const selection = useRef('');
  selection.current = `${target}:${appId}`;
  const root = `/v1/applications/${appId}`;
  const tableRoot = `${root}/tables/${tableName}`;

  /** Runs one change and refreshes, unless another application was opened meanwhile. */
  const change = async (path: string, options: RequestInit) => {
    const started = selection.current;
    setBusy(true);
    try {
      await applicationRequest(path, options, target);
      if (selection.current === started) { setDialog(null); await reload(); }
      onChanged?.();
    } catch (failure) {
      if (selection.current === started) report(failure);
      throw failure;
    } finally { setBusy(false); }
  };
  const post = (path: string, payload: unknown) => change(path, { method: 'POST', body: JSON.stringify(payload) });
  const remove = (title: string, path: string, content?: string) => confirmDanger({ title, content, onOk: () => change(path, { method: 'DELETE' }) });
  const exportCsv = async () => {
    try {
      const response = await authFetch(`${getApiUrl()}${tableRoot}/export`, { headers: target === 'local' ? { [LOCAL_TARGET_HEADER]: 'local' } : {} });
      if (!response.ok) throw new Error(t('导出失败'));
      saveBlob(await response.blob(), `${tableName}.csv`);
    } catch (failure) { report(failure); }
  };

  if (error && !apps.length) return <LoadError title={t('数据加载失败')} reason={error} onRetry={() => void reload()} />;
  if (loading && !apps.length) return <SkeletonLines rows={5} />;
  if (!available) return <p className="jx-sites-note">{t('数据库与 MCP 托管未启用，请联系管理员')}</p>;
  if (!selected) return <p className="jx-sites-note">{t('该站点暂无数据库')}{onEdit && <Button size="small" onClick={onEdit}>{t('在对话中添加')}</Button>}</p>;

  const gone = t('数据及恢复历史将一并删除，不可恢复。');
  const tables: MenuProps['items'] = [
    ...apps.map(app => ({ key: app.id, type: 'group' as const, label: app.title, children: Object.keys(app.tables).map(name => ({
      key: `${app.id}/${name}`, label: name, extra: app.id === appId && name === tableName ? <Check /> : undefined,
      onClick: () => { setAppId(app.id); setTableName(name); },
    })) })),
    { type: 'divider' },
    { key: 'create', icon: <Plus />, label: t('新建数据表'), onClick: () => setDialog('create') },
  ];
  const actions: MenuProps['items'] = [
    ...(table ? [
      { key: 'fields', icon: <Columns3 />, label: t('查看字段'), onClick: () => setDialog('fields') },
      { key: 'import', icon: <Upload />, label: t('导入数据'), onClick: () => setDialog('import') },
      { key: 'export', icon: <Download />, label: t('导出 CSV'), onClick: () => void exportCsv() },
    ] : []),
    { key: 'refresh', icon: <RefreshCw />, label: t('刷新'), onClick: () => void reload() },
    ...(table ? [{ key: 'restore', icon: <History />, label: t('恢复历史版本'), onClick: () => setDialog('restore') }] : []),
    ...(siteId && table ? [{ key: 'mcp', icon: <Plug />, label: t('发布 MCP 服务'), onClick: () => setDialog('mcp') }] : []),
    { type: 'divider' as const },
    ...(table ? [{ key: 'drop', icon: <Trash2 />, label: t('删除数据表'), onClick: () => remove(t('删除数据表 {name}？', { name: tableName }), tableRoot, gone) }] : []),
    { key: 'delete', icon: <Trash2 />, label: t('删除应用'), onClick: () => remove(t('删除应用“{name}”？', { name: selected.title }), root, gone) },
  ];
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  return <div className="jx-sites-data">
    <div className="jx-sites-inline">
      <Dropdown trigger={['click']} menu={{ items: tables }} disabled={busy}>
        <Button aria-label={t('选择数据表')}>{table ? t('{name}，{n} 条', { name: tableName, n: total }) : t('暂无数据表')}<ChevronDown /></Button>
      </Dropdown>
      <MoreMenu label={t('数据表操作')} items={actions} />
      {pages > 1 && <span className="jx-sites-pager">
        <IconButton label={t('上一页')} icon={<ChevronLeft />} disabled={page <= 1} onClick={() => setPage(page - 1)} />
        {page} / {pages}
        <IconButton label={t('下一页')} icon={<ChevronRight />} disabled={page >= pages} onClick={() => setPage(page + 1)} />
      </span>}
    </div>
    {error && <p className="jx-sites-note is-error" role="alert">{error}</p>}
    {table?.public_replace && <p className="jx-sites-note"><CircleAlert />{t('访客可清空全部记录，仅保留最近 20 个版本')}</p>}
    {table && <Table size="small" rowKey="id" loading={busy || loading} dataSource={records} scroll={{ x: 'max-content' }} pagination={false}
      locale={{ emptyText: t('暂无记录') }}
      columns={[
        ...[...table.columns.map(field => field.name), 'created_at', 'id'].map(field => ({
          title: field === 'created_at' ? t('提交') : field === 'id' ? t('编号') : field, dataIndex: field, ellipsis: true,
          render: field === 'created_at' ? (value: string) => formatListTime(value) : cell,
        })),
        { key: 'delete', width: 44, render: (_: unknown, row: RecordRow) => <IconButton className="jx-reveal" label={t('删除记录')} icon={<Trash2 />} disabled={busy}
          onClick={() => remove(t('删除这条记录？'), `${tableRoot}/records/${row.id}?version=${row.version}`)} /> },
      ]} />}

    {table && <Modal open={dialog === 'fields'} title={tableName} footer={null} width={480} centered onCancel={() => setDialog(null)}>
      <Table size="small" rowKey="name" pagination={false} dataSource={table.columns} columns={[
        { title: t('字段'), dataIndex: 'name' },
        { title: t('类型'), dataIndex: 'type', render: (type: string) => FIELD_TYPES[type] ?? type },
        { title: t('必填'), dataIndex: 'required', render: (value: boolean) => value ? t('是') : '' },
        { title: t('唯一'), dataIndex: 'unique', render: (value: boolean) => value ? t('是') : '' },
      ]} />
      <p className="jx-sites-note">{table.public_insert ? t('访客可提交，仅管理员可查看') : t('仅管理员可访问')}</p>
    </Modal>}
    <Modal open={dialog === 'mcp'} title={t('发布 MCP 服务')} footer={null} width={640} centered destroyOnHidden onCancel={() => setDialog(null)}>
      <MCPManagementPanel app={selected} target={target} onChanged={async () => { await reload(); onChanged?.(); }} />
    </Modal>
    {dialog === 'create' && <NewTableModal busy={busy} onCancel={() => setDialog(null)} onCreate={definition => post(`${root}/tables`, definition)} />}
    {dialog === 'import' && <ImportRecordsModal table={tableName} busy={busy} onCancel={() => setDialog(null)} onImport={rows => post(`${tableRoot}/records`, { rows })} />}
    {dialog === 'restore' && <RestoreHistoryModal root={tableRoot} target={target} total={total} busy={busy} onCancel={() => setDialog(null)}
      onRestore={(id, revision) => post(`${tableRoot}/history/${id}/restore`, { revision })} />}
  </div>;
}

interface Snapshot { id: string; created_at: string }

function RestoreHistoryModal({ root, target, total, busy, onCancel, onRestore }: {
  root: string; target: Target; total: number; busy: boolean; onCancel: () => void; onRestore: (id: string, revision: string) => Promise<void>;
}) {
  const [history, setHistory] = useState<Snapshot[]>();
  const [revision, setRevision] = useState('');
  const [picked, setPicked] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    // The revision proves nobody changed the table between choosing and restoring.
    Promise.all([
      applicationRequest<{ items: Snapshot[] }>(root + '/history', {}, target),
      applicationRequest<{ revision: string }>(root + '/collection', {}, target),
    ]).then(([data, current]) => { if (live) { setHistory(data.items); setRevision(current.revision); } })
      .catch((failure: Error) => { if (live) setError(failure.message); });
    return () => { live = false; };
  }, [root, target]);
  return <Modal open centered width={400} closable={false} title={t('恢复历史版本')} okText={t('恢复')} cancelText={t('取消')} cancelButtonProps={{ type: 'text' }}
    okButtonProps={{ disabled: !picked }} confirmLoading={busy} onCancel={onCancel} onOk={() => void onRestore(picked, revision).catch(() => undefined)}>
    {error ? <p className="jx-sites-note is-error" role="alert">{error}</p> : !history ? <SkeletonLines />
      : !history.length ? <p className="jx-sites-note">{t('暂无历史版本')}</p>
      : <><Radio.Group className="jx-sites-history" value={picked} onChange={event => setPicked(event.target.value)}
          options={history.map(item => ({ value: item.id, label: formatMonthDayTime(item.created_at) }))} />
        <p className="jx-sites-hint">{t('当前 {n} 条记录将被替换并重新编号，当前版本保留在历史中。', { n: total })}</p></>}
  </Modal>;
}

function useApplicationData(siteId: string | undefined, target: Target, applicationId?: string) {
  const source = useApplications(target);
  const apps = source.apps.filter((app) =>
    (!siteId || app.site_id === siteId) && (!applicationId || app.id === applicationId),
  );
  const [requestedAppId, setAppId] = useState('');
  const [requestedTable, setTableName] = useState('');
  const [pagination, setPagination] = useState({ key: '', page: 1 });
  const [result, setResult] = useState<{ key: string; records: RecordRow[]; total: number; error: string }>({
    key: '', records: [], total: 0, error: '',
  });
  const selected = apps.find((app) => app.id === requestedAppId) || apps[0];
  const appId = selected?.id || '';
  const tableKeys = Object.keys(selected?.tables || {});
  const tableName = tableKeys.includes(requestedTable) ? requestedTable : tableKeys[0] || '';
  const table = selected?.tables[tableName];
  const selection = `${target}:${appId}:${tableName}`;
  const page = pagination.key === selection ? pagination.page : 1;
  const setPage = (next: number) => setPagination({ key: selection, page: next });
  const queryKey = `${selection}:${page}:${source.revision}`;

  useEffect(() => {
    if (!appId || !tableName) return;
    const controller = new AbortController();
    applicationRequest<{ items: RecordRow[]; total: number }>(
      `/v1/applications/${appId}/tables/${tableName}/records?limit=20&offset=${(page - 1) * 20}`,
      { signal: controller.signal }, target,
    ).then((response) => {
      if (!controller.signal.aborted) setResult({ key: queryKey, records: response.items, total: response.total, error: '' });
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setResult({ key: queryKey, records: [], total: 0,
        error: failure instanceof Error ? failure.message : String(failure) });
    });
    return () => controller.abort();
  }, [appId, tableName, page, queryKey, target]);

  const current = result.key === queryKey;
  return { available: source.available, apps, appId, setAppId, tableName, setTableName, selected, table,
    records: current ? result.records : [], total: current ? result.total : 0, page, setPage,
    loading: source.loading || (!!appId && !!tableName && !current),
    error: source.error || (current ? result.error : ''), reload: source.reload };
}

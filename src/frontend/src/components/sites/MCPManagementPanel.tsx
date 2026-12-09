import { useEffect, useRef, useState } from 'react';
import { Button, Input, message } from 'antd';
import { Copy, Pencil, Plus } from 'lucide-react';
import { t } from '../../i18n';
import { copyToClipboard } from '../../utils/clipboard';
import { AskCard, IconButton, List, Row, confirmDanger } from '../ui';
import { applicationRequest, type Application, type MCPPublishReceipt, type MCPToolDefinition, type Target } from './applicationApi';
import { applicationMcpUrl } from './applicationFormatting';
import { McpToolForm } from './McpToolForm';

async function copy(text: string) {
  if (await copyToClipboard(text)) message.success(t('已复制')); else message.error(t('复制失败，请手动复制'));
}

/** Address, tools and access of one MCP service. Saving a tool publishes the whole set again. */
export function MCPManagementPanel({ app, target, onChanged }: { app: Application; target: Target; onChanged: () => void | Promise<void> }) {
  const [busy, setBusy] = useState(false);
  /** Index of the tool being edited; the length of the list adds a new one. */
  const [editing, setEditing] = useState<number | null>(null);
  const [receipt, setReceipt] = useState<MCPPublishReceipt | null>(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const url = applicationMcpUrl(app.id);

  const publish = async (tools: MCPToolDefinition[] | null) => {
    setBusy(true);
    try {
      const result = await applicationRequest<MCPPublishReceipt>(`/v1/applications/${app.id}/mcp`,
        tools ? { method: 'POST', body: JSON.stringify({ tools }) } : { method: 'DELETE' }, target);
      // Refresh the list even if the user moved on while the server saved.
      await onChanged();
      if (!mounted.current) return;
      setEditing(null);
      setReceipt(tools ? result : null);
    } catch (error) {
      if (mounted.current) message.error(error instanceof Error ? error.message : t('操作失败'));
      throw error;
    } finally {
      if (mounted.current) setBusy(false);
    }
  };
  // Publishing replaces the credential, so every save asks first while clients are connected.
  const save = (tools: MCPToolDefinition[]) => {
    const run = () => publish(tools).catch(() => undefined);
    if (!app.mcp_enabled) return void run();
    confirmDanger({ title: t('更新 MCP 工具？'), content: t('访问凭据将更新，旧凭据立即失效。'), okText: t('更新'), onOk: run });
  };
  const revoke = () => confirmDanger({
    title: t('撤销 MCP 访问？'), content: t('所有客户端立即不能使用这个服务。'), okText: t('撤销'), onOk: () => publish(null),
  });

  if (!Object.keys(app.tables).length) return <p className="jx-sites-note">{t('请先创建数据表，再发布 MCP 服务')}</p>;
  const form = (index: number) => <McpToolForm key={index} app={app} tool={app.tools[index]} busy={busy} onCancel={() => setEditing(null)}
    onSave={tool => save(index < app.tools.length ? app.tools.map((item, i) => i === index ? tool : item) : [...app.tools, tool])}
    onRemove={app.tools.length > 1 && index < app.tools.length ? () => save(app.tools.filter((_, i) => i !== index)) : undefined} />;
  return <div className="jx-sites-mcp">
    {receipt?.token && <AskCard title={t('请立即复制，凭据仅显示一次')}>
      <div className="jx-sites-inline"><Input readOnly aria-label={t('MCP 访问凭据')} value={receipt.token} />
        <Button type="primary" onClick={() => void copy(receipt.token!)}>{t('复制')}</Button></div>
    </AskCard>}
    {receipt?.project_synced === false && <p className="jx-sites-note is-error" role="alert">{t('项目定义没有同步成功，请在项目中核对版本')}</p>}
    {(receipt?.installed === false || receipt?.connection_verified === false) && <p className="jx-sites-note is-error" role="alert">
      {t('个人连接验证失败')}<Button size="small" loading={busy} onClick={() => save(app.tools)}>{t('重新发布')}</Button></p>}
    {app.mcp_enabled ? <div className="jx-sites-inline">
      <Input readOnly aria-label={t('MCP 地址')} value={url} suffix={<Copy role="button" aria-label={t('复制链接')} onClick={() => void copy(url)} />} />
      <Button type="text" disabled={busy} onClick={revoke}>{t('撤销访问')}</Button>
    </div> : <p className="jx-sites-note">{t('尚未发布，客户端无法连接')}
      {app.tools.length > 0 && <Button type="primary" size="small" loading={busy} onClick={() => save(app.tools)}>{t('发布')}</Button>}</p>}
    <List>
      {app.tools.map((tool, index) => index === editing ? form(index) : <Row key={tool.name} title={tool.name} className="jx-sites-tool"
        detail={tool.description + (tool.filters.length ? `\u3000${t('按 {fields} 筛选', { fields: tool.filters.join('、') })}` : '')}
        actions={<IconButton label={t('修改')} icon={<Pencil />} disabled={busy} onClick={() => setEditing(index)} />} />)}
      {editing === app.tools.length && form(editing)}
    </List>
    {editing === null && app.tools.length < 30 && <Button className="jx-sites-add" icon={<Plus />} disabled={busy} onClick={() => setEditing(app.tools.length)}>{t('添加工具')}</Button>}
  </div>;
}

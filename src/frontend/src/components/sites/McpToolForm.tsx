import { Button, Form, Input, Select } from 'antd';
import { t } from '../../i18n';
import type { Application, MCPToolDefinition } from './applicationApi';
import { isMcpField } from './mcpToolFields';

const IDENTIFIER = /^[a-z][a-z0-9_]{0,47}$/;
const RESERVED = new Set(['id', 'version', 'created_at', '_request_key']);

/** One tool, edited where it is listed. */
export function McpToolForm({ app, tool, busy, onSave, onCancel, onRemove }: {
  app: Application; tool?: MCPToolDefinition; busy: boolean;
  onSave: (tool: MCPToolDefinition) => void; onCancel: () => void; onRemove?: () => void;
}) {
  const [form] = Form.useForm<MCPToolDefinition>();
  const tables = Object.keys(app.tables);
  const columnsOf = (table: string) => (app.tables[table]?.columns ?? []).filter(column => isMcpField(column.name));
  const initial = tool ?? { name: '', description: '', table: tables[0], fields: columnsOf(tables[0]).map(column => column.name), filters: [] };
  const columns = columnsOf(Form.useWatch('table', form) ?? initial.table);
  return <Form form={form} className="jx-sites-toolForm" colon={false} requiredMark={false} labelAlign="left" labelCol={{ flex: '88px' }} disabled={busy}
    initialValues={initial} onFinish={onSave}>
    <Form.Item name="name" label={t('名称')} rules={[
      { required: true, message: t('请输入工具名称') },
      { pattern: IDENTIFIER, message: t('小写字母开头，只用小写字母、数字和下划线') },
      { validator: async (_, value: string) => {
        if (RESERVED.has(value)) throw new Error(t('该名称为保留名称'));
        if (app.tools.some(item => item !== tool && item.name === value)) throw new Error(t('工具名称不能重复'));
      } },
    ]}><Input autoFocus maxLength={48} /></Form.Item>
    <Form.Item name="description" label={t('说明')} rules={[{ required: true, whitespace: true, message: t('请输入工具说明') }]}>
      <Input.TextArea autoSize={{ minRows: 1, maxRows: 3 }} maxLength={1000} /></Form.Item>
    <Form.Item name="table" label={t('数据表')} rules={[{ required: true }]}>
      <Select options={tables.map(name => ({ value: name, label: name }))} onChange={() => form.setFieldsValue({ fields: [], filters: [] })} /></Form.Item>
    <Form.Item name="fields" label={t('返回')} rules={[{ required: true, type: 'array', min: 1, message: t('请至少选择一个返回字段') }]}>
      <Select mode="multiple" options={columns.map(column => ({ value: column.name, label: column.name }))} /></Form.Item>
    <Form.Item name="filters" label={t('筛选字段')}>
      <Select mode="multiple" options={columns.filter(column => column.type !== 'json').map(column => ({ value: column.name, label: column.name }))} /></Form.Item>
    <div className="jx-sites-inline">
      <Button type="primary" size="small" htmlType="submit" loading={busy}>{t('保存')}</Button>
      <Button type="text" size="small" onClick={onCancel}>{t('取消')}</Button>
      {onRemove && <Button type="text" size="small" onClick={onRemove}>{t('删除工具')}</Button>}
    </div>
  </Form>;
}

import { useState } from 'react';
import { Button, Checkbox, Input, Modal, Segmented, Select } from 'antd';
import { Plus, X } from 'lucide-react';
import { t } from '../../i18n';
import { IconButton, confirmDanger } from '../ui';
import { FIELD_TYPES } from '../../constants/workbench';

interface Field { name: string; type: string; required: boolean; unique: boolean }
interface Definition { name: string; columns: Field[]; public_insert?: boolean; public_replace?: boolean }
const emptyField = (): Field => ({ name: '', type: 'text', required: false, unique: false });
const modal = { centered: true, cancelText: t('取消'), cancelButtonProps: { type: 'text' as const } };

/** Parses a pasted definition; the message is shown under the editor. */
function parse<T>(text: string): { value?: T; error?: string } {
  try { return { value: JSON.parse(text) as T }; } catch (error) { return { error: (error as Error).message }; }
}

export function NewTableModal({ busy, onCancel, onCreate }: { busy: boolean; onCancel: () => void; onCreate: (definition: Definition) => Promise<void> }) {
  const [definition, setDefinition] = useState<Definition>({ name: '', columns: [emptyField()], public_insert: true, public_replace: false });
  const [json, setJson] = useState<string | null>(null);
  const [error, setError] = useState('');
  const patch = (index: number, change: Partial<Field>) => setDefinition({ ...definition, columns: definition.columns.map((field, i) => i === index ? { ...field, ...change } : field) });
  const switchMode = (mode: string) => {
    if (mode === 'json') { setJson(JSON.stringify(definition, null, 2)); return; }
    const parsed = parse<Definition>(json ?? '');
    if (!parsed.value) { setError(parsed.error ?? ''); return; }
    setError(''); setDefinition({ ...parsed.value, columns: parsed.value.columns ?? [] }); setJson(null);
  };
  const create = () => {
    const parsed = json === null ? { value: definition } : parse<Definition>(json);
    if (!parsed.value) { setError(parsed.error ?? ''); return; }
    const value = parsed.value;
    const run = () => onCreate(value).catch(() => undefined);
    if (value.public_replace) confirmDanger({ title: t('允许访客替换全部记录？'), content: t('访客可清空全部记录，仅保留最近 20 个版本。'), okText: t('允许'), onOk: run });
    else void run();
  };
  const incomplete = json === null && (!definition.name || definition.columns.some(field => !field.name));
  return <Modal open {...modal} width={620} okText={t('创建')} confirmLoading={busy} okButtonProps={{ disabled: incomplete }} onCancel={onCancel} onOk={create}
    title={<span className="jx-sites-modalTitle">{t('新建数据表')}<Segmented size="small" value={json === null ? 'form' : 'json'} onChange={switchMode}
      options={[{ value: 'form', label: t('表格') }, { value: 'json', label: 'JSON' }]} /></span>} closable={false}>
    {json !== null ? <Input.TextArea aria-label={t('JSON 定义')} autoSize={{ minRows: 12, maxRows: 20 }} value={json} onChange={event => setJson(event.target.value)} />
      : <div className="jx-sites-fields">
        <Input autoFocus aria-label={t('数据表名称')} placeholder={t('数据表名称，用小写字母')} value={definition.name} onChange={event => setDefinition({ ...definition, name: event.target.value })} />
        {definition.columns.map((field, index) => <div key={index}>
          <Input aria-label={t('字段名称')} placeholder={t('字段名称')} value={field.name} onChange={event => patch(index, { name: event.target.value })} />
          <Select aria-label={t('类型')} value={field.type} options={Object.entries(FIELD_TYPES).map(([value, label]) => ({ value, label }))}
            onChange={type => patch(index, { type, ...(type === 'json' ? { unique: false } : {}) })} />
          <Checkbox checked={field.required} onChange={event => patch(index, { required: event.target.checked })}>{t('必填')}</Checkbox>
          <Checkbox checked={field.unique} disabled={field.type === 'json'} onChange={event => patch(index, { unique: event.target.checked })}>{t('唯一')}</Checkbox>
          <IconButton label={t('删除字段')} icon={<X />} disabled={definition.columns.length === 1}
            onClick={() => setDefinition({ ...definition, columns: definition.columns.filter((_, i) => i !== index) })} />
        </div>)}
        <Button icon={<Plus />} onClick={() => setDefinition({ ...definition, columns: [...definition.columns, emptyField()] })}>{t('字段')}</Button>
        <div>
          <Checkbox checked={definition.public_insert} onChange={event => setDefinition({ ...definition, public_insert: event.target.checked })}>{t('访客可提交')}</Checkbox>
          <Checkbox checked={definition.public_replace} onChange={event => setDefinition({ ...definition, public_replace: event.target.checked })}>{t('访客可替换全部记录')}</Checkbox>
        </div>
      </div>}
    {error && <p className="jx-sites-note is-error" role="alert">{error}</p>}
  </Modal>;
}

export function ImportRecordsModal({ table, busy, onCancel, onImport }: {
  table: string; busy: boolean; onCancel: () => void; onImport: (rows: unknown[]) => Promise<void>;
}) {
  const [json, setJson] = useState('[]');
  const parsed = parse<unknown>(json);
  // Files exported by older versions wrap the list in { rows }.
  const rows = Array.isArray(parsed.value) ? parsed.value : (parsed.value as { rows?: unknown[] } | undefined)?.rows;
  return <Modal open {...modal} width={560} closable={false} title={t('导入到 {name}', { name: table })} okText={t('导入 {n} 条', { n: rows?.length ?? 0 })}
    okButtonProps={{ disabled: !rows?.length }} confirmLoading={busy} onCancel={onCancel} onOk={() => void onImport(rows ?? []).catch(() => undefined)}>
    <Input.TextArea autoFocus aria-label={t('JSON 定义')} autoSize={{ minRows: 10, maxRows: 18 }} value={json} onChange={event => setJson(event.target.value)} />
    {parsed.error && <p className="jx-sites-note is-error" role="alert">{parsed.error}</p>}
  </Modal>;
}

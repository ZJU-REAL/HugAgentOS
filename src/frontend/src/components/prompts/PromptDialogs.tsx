import { useState } from 'react';
import { Button, Form, Input, Modal, Select } from 'antd';
import { t } from '../../i18n';
import type { PromptVersion } from './promptTypes';

export type PromptDialog = 'version' | 'copy' | 'rename' | 'kind';
interface PromptDialogsProps { open: PromptDialog; version?: PromptVersion; versions: PromptVersion[]; onClose: () => void; /** 抛错时弹窗留着并显示原因 */ onSubmit: (values: Record<string, string>) => Promise<void> }

const TITLES = { version: t('新版本'), copy: t('复制'), rename: t('改名称和说明'), kind: t('新分类') };
const KEY_RULE = { pattern: /^[a-z0-9_-]+$/, message: t('只能用小写字母、数字、下划线和短横线') };

export function PromptDialogs({ open, version, versions, onClose, onSubmit }: PromptDialogsProps) {
  const [form] = Form.useForm();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const start = open === 'rename' ? { name: version?.name, description: version?.description } : open === 'copy' ? { id: `${version?.id}_copy` } : { from_id: version?.id };
  const submit = async (values: Record<string, string>) => { setBusy(true); setError(''); try { await onSubmit(values); } catch (reason) { setError((reason as Error).message); } finally { setBusy(false); } };
  const id = <Form.Item name="id" label={t('版本 ID')} rules={[{ required: true, whitespace: true, message: t('请填写版本 ID') }]}><Input autoFocus={open === 'copy'} placeholder="v5" /></Form.Item>;
  return <Modal open title={TITLES[open]} width={360} onCancel={onClose} destroyOnHidden
    footer={<><Button type="text" onClick={onClose}>{t('取消')}</Button><Button type="primary" loading={busy} onClick={form.submit}>{open === 'copy' ? t('复制') : open === 'rename' ? t('保存') : t('新建')}</Button></>}>
    <Form form={form} layout="vertical" requiredMark={false} initialValues={start} onFinish={submit}>
      {open === 'copy' && id}
      {(open === 'version' || open === 'rename') && <Form.Item name="name" label={t('名称')} rules={[{ required: true, whitespace: true, message: t('请填写名称') }]}><Input autoFocus /></Form.Item>}
      {open === 'version' && <Form.Item name="from_id" label={t('基于版本')}><Select allowClear placeholder={t('空白')} options={versions.map(item => ({ value: item.id, label: item.name || item.id }))} /></Form.Item>}
      {(open === 'version' || open === 'rename') && <Form.Item name="description" label={t('说明')}><Input.TextArea autoSize={{ minRows: 1, maxRows: 4 }} /></Form.Item>}
      {open === 'version' && id}
      {open === 'kind' && <><Form.Item name="label" label={t('名称')} rules={[{ required: true, whitespace: true, message: t('请填写名称') }]}><Input autoFocus maxLength={60} /></Form.Item>
        <Form.Item name="key" label={t('标识')} rules={[{ required: true, message: t('请填写标识') }, KEY_RULE]}><Input maxLength={64} placeholder="research_report" /></Form.Item></>}
    </Form>
    {error && <p role="alert" className="jx-promptError">{error}</p>}
  </Modal>;
}

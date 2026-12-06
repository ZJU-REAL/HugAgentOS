import { Button, Form, Input } from 'antd';
import { t } from '../../../i18n';
import { AskCard } from '../../ui';

export interface CredentialField { key: string; label?: string; required?: boolean; placeholder?: string; help?: string }

interface CredentialsCardProps { title: string; fields: CredentialField[]; busy: boolean; okText?: string; onSubmit: (values: Record<string, string>) => void; onCancel: () => void }

/** 安装前要填的密钥，直接在详情里填。 */
export function CredentialsCard({ title, fields, busy, okText = t('安装'), onSubmit, onCancel }: CredentialsCardProps) {
  const [form] = Form.useForm<Record<string, string>>();
  const submit = (values: Record<string, string>) => onSubmit(Object.fromEntries(Object.entries(values).map(([key, value]) => [key, (value || '').trim()]).filter(([, value]) => value)));
  return <AskCard title={title} actions={<>
    <Button type="primary" size="small" loading={busy} onClick={form.submit}>{okText}</Button>
    <Button type="text" size="small" onClick={onCancel}>{t('取消')}</Button>
  </>}>
    <Form form={form} layout="vertical" className="jx-libForm" onFinish={submit}>
      {fields.map((field, index) => {
        const label = field.label || field.key;
        return <Form.Item key={field.key} name={field.key} label={field.required ? label : t('{name}（选填）', { name: label })} tooltip={field.help} className="is-full"
          rules={field.required ? [{ required: true, whitespace: true, message: t('请填写{label}', { label }) }] : []}>
          <Input.Password autoFocus={index === 0} autoComplete="new-password" placeholder={field.placeholder} />
        </Form.Item>;
      })}
    </Form>
  </AskCard>;
}

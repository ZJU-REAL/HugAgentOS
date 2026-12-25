import { Button, Form, Input, Select, message } from 'antd';
import { installMcpMarketItem, startMcpMarketOAuth } from '../../api';
import type { McpMarketItem } from '../../types';
import { t } from '../../i18n';
import { AskCard } from '../ui';
import { useMcpOAuthFlow } from './mcpOAuthPopup';
import { OAuthProgressCard } from './OAuthProgressCard';

interface McpInstallCardProps { item: McpMarketItem; onDone: (result: { server_id?: string; action?: string }) => void; onCancel: () => void }

export function McpInstallCard({ item, onDone, onCancel }: McpInstallCardProps) {
  const [form] = Form.useForm();
  const picked = Form.useWatch('auth_method', form);
  const { busy, stage, loginUrl, abort, execute } = useMcpOAuthFlow();

  const managed = item.credentials_managed_by_admin;
  const methods = managed ? [] : item.auth_config?.methods || [];
  const methodId = picked || item.auth_config?.default_method;
  const method = methods.find((row) => row.id === methodId);
  const oauth = method?.type === 'oauth2' ? method : undefined;
  const fields = managed ? [] : (item.auth_schema || []).filter((f) => !f.methods?.length || f.methods.includes(methodId));
  const docUrl = fields.find((f) => f.doc_url)?.doc_url;
  const okText = item.installed ? (managed ? t('重新安装') : t('更新凭据')) : oauth ? t('登录并安装') : t('安装');
  const cancel = () => { abort(); onCancel(); };

  const submit = () => void execute(
    !!oauth,
    () => form.validateFields(),
    async (values, runOAuth) => {
      const result = oauth
        ? await runOAuth(await startMcpMarketOAuth({ slug: item.slug, auth_method: methodId, credentials: values.credentials || {}, client_id: values.oauth_client_id || '', client_secret: values.oauth_client_secret || '' }))
        : await installMcpMarketItem(item.slug, values.credentials || {}, methodId);
      onDone(result);
    },
    (reason) => message.error(reason || t('安装失败')),
  );

  if (busy && oauth) return <OAuthProgressCard stage={stage} url={loginUrl} lastStep={t('读取工具')} cancelText={t('取消安装')} onCancel={cancel} />;
  const title = item.listing_notice.install_notice || (oauth ? t('登录{name}后才能用', { name: item.display_name }) : fields.length ? t('填了凭据才能用') : t('重新安装“{name}”？', { name: item.display_name }));
  return <AskCard title={title} actions={<>
    <Button type="primary" size="small" loading={busy} onClick={submit}>{okText}</Button>
    <Button type="text" size="small" onClick={cancel}>{t('取消')}</Button>
    {docUrl && <a href={docUrl} target="_blank" rel="noreferrer">{t('获取方式')}</a>}
  </>}>
    <Form form={form} layout="vertical" className="jx-libForm" initialValues={{ auth_method: item.auth_config?.default_method }} onFinish={submit}>
      {methods.length > 1 && <Form.Item name="auth_method" label={t('登录方式')} className="is-full"><Select options={methods.map((row) => ({ value: row.id, label: row.label }))} /></Form.Item>}
      {oauth?.client_id_required && <Form.Item name="oauth_client_id" label={t('客户端 ID')} rules={[{ required: true, message: t('请填写客户端 ID') }]}><Input autoComplete="off" /></Form.Item>}
      {oauth?.client_secret_required && <Form.Item name="oauth_client_secret" label={t('客户端密钥')} rules={[{ required: true, message: t('请填写客户端密钥') }]}><Input.Password autoComplete="new-password" /></Form.Item>}
      {fields.map((field) => <Form.Item key={field.key} name={['credentials', field.key]} tooltip={field.help_text || undefined} className={fields.length === 1 ? 'is-full' : undefined}
        label={field.required ? field.label || field.key : t('{name}（选填）', { name: field.label || field.key })} rules={field.required ? [{ required: true, message: t('请填写该凭据') }] : []}>
        {field.secret ? <Input.Password autoComplete="new-password" placeholder={field.placeholder} /> : <Input placeholder={field.placeholder} />}
      </Form.Item>)}
    </Form>
  </AskCard>;
}

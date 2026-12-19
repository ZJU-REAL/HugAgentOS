import { useState } from 'react';
import { Button, Form, Input, Select, message } from 'antd';
import { ChevronDown, ChevronRight, Copy } from 'lucide-react';
import { createMyMcpServer, startMyMcpOAuth } from '../../api';
import { t } from '../../i18n';
import { copyToClipboard } from '../../utils/clipboard';
import { AskCard, IconButton } from '../ui';
import { LibraryDetail, useUnsavedGuard } from './library';
import { useMcpOAuthFlow } from './mcpOAuthPopup';
import { OAuthProgressCard } from './OAuthProgressCard';

type AuthKind = 'none' | 'header' | 'oauth';

function parseHeaders(text: unknown): Record<string, string> {
  if (typeof text !== 'string') return {};
  return Object.fromEntries(text.split('\n').map((l) => [l, l.indexOf('=')] as const).filter(([, i]) => i > 0).map(([l, i]) => [l.slice(0, i).trim(), l.slice(i + 1).trim()]));
}

export function McpEditor({ onAdded, onClose }: { onAdded: (serverId?: string) => void; onClose: () => void }) {
  const [form] = Form.useForm();
  const auth: AuthKind = Form.useWatch('auth', form) ?? 'none';
  const name = Form.useWatch('display_name', form);
  const address = Form.useWatch('url', form);
  const { busy, setBusy, stage, loginUrl, abort, execute } = useMcpOAuthFlow();
  const [more, setMore] = useState(false);
  const [error, setError] = useState('');
  const [plainAccepted, setPlainAccepted] = useState(false);
  const [askPlain, setAskPlain] = useState(false);
  useUnsavedGuard(() => form.isFieldsTouched());
  const callback = `${window.location.origin}/api/v1/mcp-market/oauth/callback`;

  const submit = (acceptPlain = plainAccepted) => {
    if (auth !== 'none' && /^http:\/\//i.test((address || '').trim()) && !acceptPlain) { setAskPlain(true); return; }
    setError('');
    void execute(
      auth === 'oauth',
      () => form.validateFields(),
      async (values, runOAuth) => {
        const server = { display_name: values.display_name, transport: values.transport, url: values.url, description: values.description || '', headers: parseHeaders(values.headers_text) };
        let added: { server_id?: string } | undefined;
        if (auth === 'oauth') added = await runOAuth(await startMyMcpOAuth({ ...server, scopes: values.scopes || [], client_id: values.oauth_client_id || '', client_secret: values.oauth_client_secret || '' }));
        else await createMyMcpServer(server);
        message.success(t('已添加'));
        onAdded(added?.server_id);
      },
      (text) => setError(text || t('添加失败')),
    );
  };

  return <Form form={form} component={false} layout="vertical" initialValues={{ transport: 'streamable_http', auth: 'none' }}>
    <LibraryDetail title={<Form.Item name="display_name" noStyle rules={[{ required: true, whitespace: true, message: t('请输入名称') }]}><Input className="jx-libName" autoFocus aria-label={t('名称')} placeholder={t('连接器名称')} maxLength={255} /></Form.Item>} actions={<>
      <Button type="primary" size="small" loading={busy} disabled={!name?.trim() || !address?.trim()} onClick={() => submit()}>{auth === 'oauth' ? t('登录并添加') : t('添加')}</Button>
      <Button type="text" size="small" onClick={() => { abort(); onClose(); }}>{t('取消')}</Button>
    </>}>
      {busy && auth === 'oauth' && <OAuthProgressCard stage={stage} url={loginUrl} lastStep={t('保存连接器')} cancelText={t('取消连接')} onCancel={() => { abort(); setBusy(false); }} />}
      {error && <AskCard title={error} actions={<><Button type="primary" size="small" onClick={() => submit()}>{t('重试')}</Button><Button size="small" onClick={() => { setError(''); form.focusField('url'); }}>{t('改地址')}</Button></>} />}
      {askPlain && <AskCard title={t('这个地址没有加密，密钥可能被看到')} actions={<><Button size="small" onClick={() => { setAskPlain(false); form.focusField('url'); }}>{t('更换地址')}</Button><Button size="small" onClick={() => { setAskPlain(false); setPlainAccepted(true); submit(true); }}>{t('仍然添加')}</Button></>} />}
      <div className="jx-libForm">
        <Form.Item name="url" label={t('地址')} className="is-full" rules={[{ required: true, message: t('请输入地址') }]}><Input placeholder="https://example.com/mcp" onChange={() => setPlainAccepted(false)} /></Form.Item>
        <Form.Item name="auth" label={t('登录方式')}><Select options={[{ value: 'none', label: t('不需要') }, { value: 'header', label: t('密钥') }, { value: 'oauth', label: t('网页授权') }]} /></Form.Item>
        <Form.Item name="transport" label={t('连接方式')}><Select options={[{ value: 'streamable_http', label: 'Streamable HTTP' }, { value: 'sse', label: 'SSE' }]} /></Form.Item>
        {auth === 'header' && <Form.Item name="headers_text" label={t('请求头')} className="is-full" rules={[{ required: true, message: t('请填写认证请求头') }]}><Input.TextArea autoSize={{ minRows: 1, maxRows: 4 }} placeholder="Authorization=Bearer xxx" /></Form.Item>}
        <Form.Item name="description" label={t('用途（选填）')} className="is-full"><Input maxLength={2000} /></Form.Item>
        {auth === 'oauth' && <>
          <div className="is-full"><Button type="text" size="small" className="jx-libMore" aria-expanded={more} icon={more ? <ChevronDown /> : <ChevronRight />} iconPlacement="end" onClick={() => setMore(!more)}>{t('高级设置')}</Button></div>
          <div className="jx-libForm is-full" hidden={!more}>
            <Form.Item name="scopes" label={t('权限范围（选填）')}><Select mode="tags" open={false} suffixIcon={null} tokenSeparators={[' ', ',']} /></Form.Item>
            <Form.Item name="headers_text" label={t('额外请求头（选填）')}><Input.TextArea autoSize={{ minRows: 1, maxRows: 4 }} placeholder="X-Tenant=acme" /></Form.Item>
            <Form.Item name="oauth_client_id" label={t('客户端 ID（选填）')}><Input autoComplete="off" /></Form.Item>
            <Form.Item name="oauth_client_secret" label={t('客户端密钥（选填）')}><Input.Password autoComplete="new-password" /></Form.Item>
            <Form.Item label={t('回调地址')} className="is-full"><Input readOnly value={callback} suffix={<IconButton size="small" label={t('复制')} icon={<Copy />} onClick={() => void copyToClipboard(callback).then((copied) => { if (copied) message.success(t('已复制')); })} />} /></Form.Item>
          </div>
        </>}
      </div>
    </LibraryDetail>
  </Form>;
}

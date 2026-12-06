import { useState } from 'react';
import { Button, Form, Input, Select } from 'antd';
import { t } from '../../i18n';
import { AskCard, confirmDanger } from '../ui';
import { OAuthProgressCard } from './OAuthProgressCard';
import type { OAuthAppValues, usePluginMcpAuthorization } from './usePluginMcpAuthorization';

interface PluginMcpAuthorizationPanelProps {
  auth: ReturnType<typeof usePluginMcpAuthorization>;
  /** 只看这一个连接器；不传就是插件的全部 */
  serverId?: string;
}

/** 插件里要登录的连接器：没登录的先登录，登录过的可以断开。 */
export function PluginMcpAuthorizationPanel({ auth, serverId }: PluginMcpAuthorizationPanelProps) {
  const { flow, errors, connect, disconnect, cancel, refresh } = auth;
  const [appFor, setAppFor] = useState('');
  const [form] = Form.useForm<OAuthAppValues>();
  const items = serverId ? auth.items.filter(item => item.server_id === serverId) : auth.items;
  return <>{items.map(item => {
    const { server_id: id, name } = item;
    if (flow?.serverId === id) return <OAuthProgressCard key={id} stage={flow.url ? 'waiting_for_user' : 'starting'} url={flow.url} lastStep={t('读取工具')} cancelText={t('取消')} onCancel={cancel} />;
    if (item.authorized) return <div key={id} className="jx-connected"><i className="jx-connectedDot" aria-hidden /><span>{t('已连接')}</span>
      <Button size="small" onClick={() => confirmDanger({ title: t('断开{name}？', { name }), content: t('智能体将不能用它的工具。'), okText: t('断开'), onOk: () => disconnect(item) })}>{t('断开')}</Button></div>;
    const title = errors[id] || (item.reachable ? t('登录{name}后才能用', { name }) : t('{name} 无响应', { name }));
    const ownApp = appFor === id;
    const login = () => void connect(item, ownApp ? () => form.validateFields() : undefined, () => setAppFor(''));
    return <AskCard key={id} title={title} actions={<>
      {item.reachable || errors[id] ? <Button type="primary" size="small" onClick={login}>{t('登录{name}', { name })}</Button> : <Button size="small" onClick={refresh}>{t('重试')}</Button>}
      {ownApp ? <Button type="text" size="small" onClick={() => setAppFor('')}>{t('取消')}</Button>
        : <Button type="text" size="small" onClick={() => { form.resetFields(); setAppFor(id); }}>{t('用自己的 OAuth 应用')}</Button>}
    </>}>
      {ownApp && <Form form={form} layout="vertical" className="jx-libForm" onFinish={login}>
        <Form.Item name="client_id" label={t('客户端 ID')} rules={[{ required: true, whitespace: true, message: t('请填写客户端 ID') }]}><Input autoComplete="off" /></Form.Item>
        <Form.Item name="client_secret" label={t('客户端密钥')}><Input.Password autoComplete="new-password" /></Form.Item>
        <Form.Item name="scopes" label={t('权限范围（选填）')} className="is-full"><Select mode="tags" open={false} suffixIcon={null} tokenSeparators={[' ', ',']} /></Form.Item>
        <Form.Item label={t('回调地址')} className="is-full"><Input readOnly value={`${window.location.origin}/api/v1/mcp-market/oauth/callback`} /></Form.Item>
      </Form>}
    </AskCard>;
  })}</>;
}

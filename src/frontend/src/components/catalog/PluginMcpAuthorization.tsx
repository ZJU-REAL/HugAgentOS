import { useState } from 'react';
import { Button, Form, Input, Modal, Select, Typography } from 'antd';
import { ApiOutlined, LinkOutlined } from '@ant-design/icons';
import type { PluginMcpAuthorization } from '../../api/plugins';
import { t } from '../../i18n';
import { AccountConnectPanel } from '../settings/AccountConnectPanel';
import type { OAuthAppValues, usePluginMcpAuthorization } from './usePluginMcpAuthorization';

interface PluginMcpAuthorizationPanelProps {
  auth: ReturnType<typeof usePluginMcpAuthorization>;
  /** Only this connector (its own detail page); omit for all of the plugin's. */
  serverId?: string;
}

function badgeOf(item: PluginMcpAuthorization, pending: boolean, error: string) {
  if (pending) return { cls: 'pending', label: t('授权中') };
  if (item.authorized) return { cls: 'connected', label: t('已连接') };
  if (error || !item.reachable) return { cls: 'error', label: t('连接异常') };
  return { cls: 'disconnected', label: t('未连接') };
}

/** Account connection of a plugin's OAuth connectors, in the same shell as Feishu / DingTalk. */
export function PluginMcpAuthorizationPanel({ auth, serverId }: PluginMcpAuthorizationPanelProps) {
  const { checking, flow, errors, connect, disconnect, cancel, refresh } = auth;
  const [appFor, setAppFor] = useState<PluginMcpAuthorization | null>(null);
  const [form] = Form.useForm<OAuthAppValues>();
  const items = serverId ? auth.items.filter((item) => item.server_id === serverId) : auth.items;

  if (items.length === 0) {
    return checking ? (
      <p className="jx-conn-hint" role="status">{t('正在检查连接器是否需要登录…')}</p>
    ) : null;
  }
  return (
    <section className="jx-pluginAuth">
      <h4 className="jx-sectionTitle">{t('账号连接')}</h4>
      {items.map((item) => {
        const pending = flow?.serverId === item.server_id;
        const error = errors[item.server_id] || '';
        return (
          <div key={item.server_id} className="jx-settings-card">
            <AccountConnectPanel
              provider="mcp"
              logo={<ApiOutlined />}
              title={item.name}
              description={t('连接你的「{name}」账号后，智能体可以你的身份使用它提供的工具。凭据安全保存在服务端，仅你本人可用。', { name: item.name })}
              badge={badgeOf(item, pending, error)}
              busy={pending}
              connected={item.authorized && !pending}
              connectLabel={t('连接账号')}
              disconnectConfirm={t('确认断开「{name}」？将清除服务端保存的凭据。', { name: item.name })}
              connecting={pending && !flow.url}
              loading={checking}
              onConnect={() => void connect(item)}
              onDisconnect={() => void disconnect(item)}
              onRefresh={refresh}
            >
              {pending && (
                <div className="jx-conn-pending">
                  <div className="jx-conn-pendingMain">
                    <div className="jx-conn-pendingTitle">
                      {flow.url ? t('请在新标签页登录并同意授权。') : t('正在连接授权服务器…')}
                    </div>
                    {flow.url && (
                      <a className="jx-conn-link" href={flow.url} target="_blank" rel="noreferrer">
                        <LinkOutlined /> {t('或点此在浏览器中打开授权页')}
                      </a>
                    )}
                    <div className="jx-conn-hint">{t('授权完成后将自动连接，无需手动刷新。')}</div>
                  </div>
                  <Button type="text" onClick={cancel}>{t('取消')}</Button>
                </div>
              )}
              {!pending && error && <div className="jx-conn-note jx-conn-note--error">{error}</div>}
              {!pending && !error && !item.reachable && (
                <div className="jx-conn-note jx-conn-note--warning">{t('服务暂时没有响应，请稍后点「刷新状态」重试。')}</div>
              )}
              {!pending && !item.authorized && (
                <div className="jx-pluginAuth-app">
                  <span className="jx-conn-hint">{t('服务方不支持自动注册？')}</span>
                  <Button type="link" size="small" onClick={() => { form.resetFields(); setAppFor(item); }}>
                    {t('使用自己的 OAuth App')}
                  </Button>
                </div>
              )}
            </AccountConnectPanel>
          </div>
        );
      })}
      <Modal
        title={t('使用自己的 OAuth App')}
        open={!!appFor}
        onCancel={() => setAppFor(null)}
        onOk={() => { if (appFor) void connect(appFor, () => form.validateFields(), () => setAppFor(null)); }}
        okText={t('连接账号')}
        cancelText={t('取消')}
      >
        <Typography.Paragraph type="secondary">
          {t('仅当服务方不支持自动注册时需要。回调地址：{url}', { url: `${window.location.origin}/api/v1/mcp-market/oauth/callback` })}
        </Typography.Paragraph>
        <Form form={form} layout="vertical">
          <Form.Item name="client_id" label="OAuth Client ID" rules={[{ required: true, whitespace: true, message: t('请填写 Client ID') }]}>
            <Input autoComplete="off" />
          </Form.Item>
          <Form.Item name="client_secret" label="OAuth Client Secret"><Input.Password autoComplete="new-password" /></Form.Item>
          <Form.Item name="scopes" label={t('Scopes（可选）')}><Select mode="tags" tokenSeparators={[' ', ',']} placeholder="read mcp" /></Form.Item>
        </Form>
      </Modal>
    </section>
  );
}

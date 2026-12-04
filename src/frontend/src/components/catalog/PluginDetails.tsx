import { PluginUpgradeCard } from '../../workbench/PluginUpgradeCard';
import { motion } from 'motion/react';
import { Switch, Typography, Button, Popconfirm, Alert } from 'antd';
import { LeftOutlined, DeleteOutlined, BulbOutlined, ApiOutlined } from '@ant-design/icons';
import { t } from '../../i18n';
import { stripMarkdown } from '../../utils/markdown';
import { staggerStyle } from '../../utils/motionTokens';
import { DRILL_IN_DETAIL } from '../../utils/motionVariants';
import { PluginAccountConnection } from './PluginAccountConnection';
import { PluginMcpAuthorizationPanel } from './PluginMcpAuthorization';
import type { usePluginMcpAuthorization } from './usePluginMcpAuthorization';
import { PluginAvatar } from './PluginIconPicker';
import type { InstalledPluginDetail, PluginSkillComponent, PluginMcpComponent } from '../../types';
import { CardTail } from '../common/CardTail';
import { MarkdownHtml } from '../common/MarkdownHtml';
export type SelectedComponent = { kind: 'skill'; data: PluginSkillComponent } | { kind: 'mcp'; data: PluginMcpComponent };
type NavDir = 'detail' | 'list' | null;
type McpAuth = ReturnType<typeof usePluginMcpAuthorization>;

export function PluginIcon({ icon, size = 28, round = true }: { icon?: string | null; size?: number; round?: boolean }) {
  return <PluginAvatar icon={icon} size={size} round={round} />;
}

export function PluginComponentDetail({component, navDir, backToPlugin, setToolDetail, onToggleComponent, mcpAuth}: {
  component: SelectedComponent; navDir: NavDir; backToPlugin: () => void;
  setToolDetail: (tool: { name: string; description?: string }) => void;
  onToggleComponent: (component: SelectedComponent, enabled: boolean) => Promise<void>;
  mcpAuth: McpAuth;
}) {
    const isSkill = component.kind === 'skill';
    const name = component.data.name;
    return (
      <motion.div key="component" className="jx-mcp-detailPage" {...(navDir === 'detail' ? DRILL_IN_DETAIL : { initial: false })}>
        <div className="jx-mcp-stickyHeader">
          <button className="jx-mcp-backBtn jx-mcp-backBtn--inline" onClick={backToPlugin}>
            <LeftOutlined style={{ fontSize: 14 }} />
          </button>
          <div className="jx-mcp-iconWrap jx-mcp-iconFallback">
            {isSkill ? <BulbOutlined style={{ color: 'var(--color-warning)' }} /> : <ApiOutlined style={{ color: 'var(--color-success)' }} />}
          </div>
          <span className="jx-mcp-detailName">{name}</span>
          <div style={{ flex: 1 }} />
          <span className="jx-mcp-enableLabel">{t('启用')}</span>
          <Switch
            checked={component.data.enabled}
            disabled={component.kind === 'mcp' && component.data.locked}
            onChange={(v) => void onToggleComponent(component, v)}
          />
        </div>

        <div className="jx-mcp-stickyBody">
          <div className="jx-sk-metaCard">
            <p className="jx-sk-metaDesc">{stripMarkdown(component.data.description) || t('暂无描述')}</p>
          </div>

          {component.kind === 'skill' ? (
            (() => {
              const sk = component.data;
              return (
                <div className="jx-mcp-detailBody">
                  {sk.instructions ? (
                    <MarkdownHtml className="jx-md jx-mcp-detailMarkdown" markdown={sk.instructions} />
                  ) : <Typography.Text type="secondary">{t('暂无指令内容')}</Typography.Text>}
                  {sk.files.length > 0 && (
                    <div style={{ marginTop: 16 }}>
                      <h4>{t('附带文件')}</h4>
                      <ul style={{ paddingLeft: 20, color: 'var(--color-text-secondary)', fontSize: 13 }}>
                        {sk.files.map((f) => <li key={f}>{f}</li>)}
                      </ul>
                    </div>
                  )}
                </div>
              );
            })()
          ) : (
            (() => {
              const mc = component.data;
              const needsLogin = mcpAuth.items.some((item) => item.server_id === mc.server_id && item.reachable && !item.authorized);
              return (
                <div className="jx-mcp-detailBody">
                  {!mc.needs_runtime && <PluginMcpAuthorizationPanel auth={mcpAuth} serverId={mc.server_id} />}
                  <h4>{t('工具列表')}（{mc.tools.length}）</h4>
                  {mc.needs_runtime && (
                    <Typography.Paragraph type="warning" style={{ fontSize: 13 }}>
                      {t('该 MCP 为 stdio 类型，需运行时环境，已安装但默认禁用。')}
                    </Typography.Paragraph>
                  )}
                  {mc.tools.length === 0 ? (
                    <Typography.Text type="secondary">{needsLogin ? t('登录后才能获取工具') : t('暂未发现工具（可能尚未连接）')}</Typography.Text>
                  ) : (
                    <div className="jx-mcp-grid" style={{ marginTop: 8 }}>
                      {mc.tools.map((tool) => (
                        <div key={tool.name} className="jx-mcp-card jx-card-lift" style={{ cursor: 'pointer' }}
                          onClick={() => setToolDetail(tool)}>
                          <div className="jx-mcp-cardTop">
                            <ApiOutlined style={{ color: 'var(--color-success)' }} />
                            <span className="jx-mcp-cardName" style={{ marginLeft: 8 }}>{tool.name}</span>
                          </div>
                          <div className="jx-mcp-cardDesc">{stripMarkdown(tool.description) || t('暂无描述')}</div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })()
          )}
        </div>
      </motion.div>
    );

}

export function PluginDetailView({pluginDetail, navDir, backToList, handleToggle, handleUninstall, openComponent, onToggleComponent, onUpgradeChanged, mcpAuth}: {
  pluginDetail: InstalledPluginDetail; navDir: NavDir; backToList: () => void;
  handleToggle: (id: string, enabled: boolean) => Promise<void>;
  handleUninstall: (id: string, name: string) => Promise<void>;
  openComponent: (component: SelectedComponent) => void;
  onToggleComponent: (component: SelectedComponent, enabled: boolean) => Promise<void>;
  onUpgradeChanged?: () => Promise<void>;
  mcpAuth: McpAuth;
}) {
    const d = pluginDetail;
    const skills: PluginSkillComponent[] = d.skills;
    const mcps: PluginMcpComponent[] = d.mcp;
    const dropped = d.import_report?.dropped;

    return (
      <motion.div key="plugin" className="jx-mcp-detailPage" {...(navDir === 'detail' ? DRILL_IN_DETAIL : { initial: false })}>
        <div className="jx-mcp-stickyHeader">
          <button className="jx-mcp-backBtn jx-mcp-backBtn--inline" onClick={backToList}>
            <LeftOutlined style={{ fontSize: 14 }} />
          </button>
          <PluginIcon icon={d.icon} size={28} />
          <span className="jx-mcp-detailName">{d.name}</span>
          <span className="jx-mcp-version" style={{ marginLeft: 4 }}>v{d.version}</span>
          <div style={{ flex: 1 }} />
          <span className="jx-mcp-enableLabel">{t('启用')}</span>
          <Switch
            checked={d.skills.some((s) => s.enabled) || d.mcp.some((m) => m.enabled)}
            onChange={(v) => void handleToggle(d.install_id, v)}
            style={{ marginRight: 8 }}
          />
          {/* Global plugins are managed by the admin; users can't uninstall them (only disable for themselves) */}
          {!d.is_global && (
            <Popconfirm title={t('确定卸载该插件？其技能与 MCP 将一并移除')}
              onConfirm={() => void handleUninstall(d.install_id, d.name)}>
              <Button danger size="small" icon={<DeleteOutlined />}>{t('卸载')}</Button>
            </Popconfirm>
          )}
        </div>

        <div className="jx-mcp-stickyBody">
          <div className="jx-sk-metaCard">
            <h4 className="jx-sk-metaName">{d.name}</h4>
            <p className="jx-sk-metaDesc">{stripMarkdown(d.description) || t('暂无描述')}</p>
          </div>

          {!d.is_global && <PluginUpgradeCard installId={d.install_id} onChanged={onUpgradeChanged} />}

          {/* Account connection (per-user OAuth device flow): when a plugin declares a connection, the one-time authorization is completed here.
              It used to be under "Settings → Integrations"; now it's consolidated into the corresponding plugin detail page. */}
          {d.connection && <PluginAccountConnection key={d.install_id} connection={d.connection} />}

          {/* Connectors of third-party services: each user signs in with their own account. */}
          {mcps.some((m) => m.transport !== 'stdio') && (
            <PluginMcpAuthorizationPanel auth={mcpAuth} />
          )}

          {/* Admin config (read-only on the user side: only see whether it's provisioned, can't modify; if not configured, prompt to contact the admin) */}
          {d.admin_config && (
            <div style={{ marginTop: 12 }}>
              <h4 className="jx-sectionTitle">{t('管理员配置')}</h4>
              {d.admin_config.configured ? (
                <Alert type="success" showIcon
                  title={t('该插件已由管理员配置，可直接使用。')} />
              ) : (
                <Alert type="warning" showIcon
                  title={t('该插件需要管理员配置后才能使用')}
                  description={t('请联系管理员在「插件」中为本插件开通相关配置（{items}）。', {
                    items: d.admin_config.fields.map((f) => f.label).join('、'),
                  })} />
              )}
            </div>
          )}

          {/* Skill components */}
          <div style={{ marginTop: 12 }}>
            <h4 className="jx-sectionTitle">{t('技能')}（{skills.length}）</h4>
            {skills.length === 0 ? <Typography.Text type="secondary">{t('该插件不含技能')}</Typography.Text> : (
              <div className="jx-mcp-grid">
                {skills.map((s, idx) => (
                  <ComponentCard
                    key={s.skill_id || s.name}
                    idx={idx}
                    icon={<BulbOutlined style={{ color: 'var(--color-warning)' }} />}
                    name={s.name}
                    desc={stripMarkdown(s.description) || t('点击查看详情')}
                    onClick={() => openComponent({ kind: 'skill', data: s })}
                    tail={<CardTail checked={s.enabled} onChange={(v) => void onToggleComponent({ kind: 'skill', data: s }, v)} />}
                  />
                ))}
              </div>
            )}
          </div>

          {/* MCP components */}
          {mcps.length > 0 && (
            <div style={{ marginTop: 16 }}>
              <h4 className="jx-sectionTitle">{t('连接器')}（{mcps.length}）</h4>
              <div className="jx-mcp-grid">
                {mcps.map((m, idx) => (
                  <ComponentCard
                    key={m.server_id || m.name}
                    idx={idx}
                    icon={<ApiOutlined style={{ color: 'var(--color-success)' }} />}
                    name={m.name}
                    desc={m.needs_runtime && m.locked
                      ? t('该 MCP 为 stdio 类型，需运行时环境，已安装但默认禁用。')
                      : t('{n} 个工具', { n: m.tools?.length ?? 0 })}
                    onClick={() => openComponent({ kind: 'mcp', data: m })}
                    tail={<CardTail checked={m.enabled} disabled={m.locked} onChange={(v) => void onToggleComponent({ kind: 'mcp', data: m }, v)} />}
                  />
                ))}
              </div>
            </div>
          )}

          {/* Not-imported components */}
          {dropped && dropped.length > 0 && (
            <div style={{ marginTop: 16 }}>
              <h4 className="jx-sectionTitle">{t('未导入组件')}（{dropped.length}）</h4>
              <ul style={{ paddingLeft: 20, color: 'var(--color-text-tertiary)', fontSize: 13 }}>
                {dropped.map((x, i) => <li key={i}>{x.type}/{x.name} — {x.reason}</li>)}
              </ul>
            </div>
          )}
        </div>
      </motion.div>
    );

}

// Skill/MCP component card inside plugin details (shared card skeleton).
function ComponentCard({ idx, icon, name, tail, desc, onClick }: {
  idx: number;
  icon: React.ReactNode;
  name: string;
  tail?: React.ReactNode;
  desc: React.ReactNode;
  onClick: () => void;
}) {
  return (
    <div className="jx-mcp-card jx-card-lift" style={staggerStyle(idx)} onClick={onClick}>
      <div className="jx-mcp-cardTop">
        {icon}
        <span className="jx-mcp-cardName" style={{ marginLeft: 8 }}>{name}</span>
        {tail}
      </div>
      <div className="jx-mcp-cardDesc">{desc}</div>
    </div>
  );
}

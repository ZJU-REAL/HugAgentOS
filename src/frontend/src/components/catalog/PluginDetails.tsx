import type { ReactNode } from 'react';
import { Button, Switch, type MenuProps } from 'antd';
import { ChevronRight } from 'lucide-react';
import { t } from '../../i18n';
import type { InstalledPluginDetail, PluginMcpComponent, PluginSkillComponent } from '../../types';
import { stripMarkdown } from '../../utils/markdown';
import { PluginUpgradeCard } from '../../workbench/PluginUpgradeCard';
import { LibraryDetail, LibraryFacts, LibraryProse, ToolList } from './library';
import { PluginAccountConnection } from './PluginAccountConnection';
import { PluginAvatar } from './PluginIconPicker';
import { PluginMcpAuthorizationPanel } from './PluginMcpAuthorization';
import type { usePluginMcpAuthorization } from './usePluginMcpAuthorization';

export type SelectedComponent = { kind: 'skill'; data: PluginSkillComponent } | { kind: 'mcp'; data: PluginMcpComponent };
type McpAuth = ReturnType<typeof usePluginMcpAuthorization>;

/** 插件里的一项技能或一个连接器。 */
export function PluginComponentDetail({ component, onBack, onToggle, mcpAuth }: {
  component: SelectedComponent; onBack: () => void; onToggle: (component: SelectedComponent, enabled: boolean) => void; mcpAuth: McpAuth;
}) {
  const { data } = component;
  const locked = component.kind === 'mcp' && component.data.locked;
  const needsLogin = component.kind === 'mcp' && mcpAuth.items.some(item => item.server_id === component.data.server_id && item.reachable && !item.authorized);
  return <LibraryDetail title={data.name} onBack={onBack} actions={!locked && <Button size="small" onClick={() => onToggle(component, !data.enabled)}>{data.enabled ? t('停用') : t('启用')}</Button>}>
    {data.description && <div>{stripMarkdown(data.description)}</div>}
    {component.kind === 'skill' ? <>
      <LibraryProse markdown={component.data.instructions} />
      <LibraryFacts items={[{ label: t('文件'), value: component.data.files.join(t('、')) }]} />
    </> : <>
      {component.data.needs_runtime ? <div>{t('缺少运行环境，无法使用')}</div> : <PluginMcpAuthorizationPanel auth={mcpAuth} serverId={component.data.server_id} />}
      {component.data.tools.length > 0 ? <ToolList tools={component.data.tools} /> : !component.data.needs_runtime && <div className="jx-libMuted">{needsLogin ? t('登录后才能看到工具') : t('还没有读到工具')}</div>}
      <LibraryFacts items={[{ label: t('连接方式'), value: component.data.transport === 'stdio' ? t('本地') : t('远程') }]} />
    </>}
  </LibraryDetail>;
}

interface PluginDetailViewProps {
  pluginDetail: InstalledPluginDetail;
  menu?: MenuProps['items'];
  openComponent: (component: SelectedComponent) => void;
  onUpgradeChanged?: () => Promise<void>;
  mcpAuth: McpAuth;
  /** 单独开关插件里的一项 */
  onToggle?: (component: SelectedComponent, enabled: boolean) => void;
  footer?: ReactNode;
  /** 刚导入时的结果 */
  children?: ReactNode;
}

export function PluginDetailView({ pluginDetail: plugin, menu, openComponent, onUpgradeChanged, mcpAuth, onToggle, footer, children }: PluginDetailViewProps) {
  const missingConfig = plugin.admin_config && !plugin.admin_config.configured ? plugin.admin_config.fields.map(field => field.label).join(t('、')) : '';
  return <LibraryDetail icon={<PluginAvatar icon={plugin.icon} name={plugin.name} size={24} />} title={plugin.name} menu={menu} footer={footer}>
    {children}
    {!plugin.is_global && <PluginUpgradeCard installId={plugin.install_id} onChanged={onUpgradeChanged} />}
    {plugin.connection && <PluginAccountConnection key={plugin.install_id} connection={plugin.connection} />}
    {plugin.mcp.some(item => item.transport !== 'stdio') && <PluginMcpAuthorizationPanel auth={mcpAuth} />}
    {missingConfig && <div>{t('需管理员配置{items}后使用', { items: missingConfig })}</div>}
    <div>{stripMarkdown(plugin.description)}</div>
    {plugin.mcp.length > 0 && <ComponentList title={t('连接器')}>
      {plugin.mcp.map(item => {
        const target: SelectedComponent = { kind: 'mcp', data: item };
        const note = item.needs_runtime && item.locked ? t('缺少运行环境') : t('{n} 个工具', { n: item.tools?.length ?? 0 });
        return <ComponentRow key={item.server_id || item.name} name={item.name} note={note} enabled={item.enabled} locked={item.locked}
          onOpen={() => openComponent(target)} onToggle={onToggle && (value => onToggle(target, value))} />;
      })}
    </ComponentList>}
    {plugin.skills.length > 0 && <ComponentList title={t('技能')}>
      {plugin.skills.map(skill => {
        const target: SelectedComponent = { kind: 'skill', data: skill };
        return <ComponentRow key={skill.skill_id || skill.name} name={skill.name} note={stripMarkdown(skill.description || '')} enabled={skill.enabled}
          onOpen={() => openComponent(target)} onToggle={onToggle && (value => onToggle(target, value))} />;
      })}
    </ComponentList>}
    <LibraryFacts items={[
      { label: t('没有导入'), value: plugin.import_report?.dropped?.length ? plugin.import_report.dropped.map(item => <div key={`${item.type}/${item.name}`}>{`${item.type}/${item.name}${t('，')}${item.reason}`}</div>) : undefined },
      { label: t('分类'), value: plugin.category }, { label: t('版本'), value: `v${plugin.version}` },
    ]} />
  </LibraryDetail>;
}

function ComponentList({ title, children }: { title: string; children: ReactNode }) {
  return <section className="jx-pluginParts"><h2>{title}</h2><ul>{children}</ul></section>;
}

/** 插件里的一项：名称和说明，右侧开关和进入详情。 */
function ComponentRow({ name, note, enabled, locked, onOpen, onToggle }: {
  name: string; note: string; enabled: boolean; locked?: boolean; onOpen: () => void; onToggle?: (enabled: boolean) => void;
}) {
  return <li>
    <button type="button" className="jx-pluginPart" aria-label={name} onClick={onOpen}>
      <strong>{name}</strong>{note && <span>{note}</span>}
    </button>
    {onToggle && !locked && <Switch size="small" checked={enabled} aria-label={enabled ? t('停用{name}', { name }) : t('启用{name}', { name })} onChange={onToggle} />}
    <button type="button" className="jx-iconBtn jx-pluginPartOpen" aria-label={t('查看{name}', { name })} onClick={onOpen}><ChevronRight /></button>
  </li>;
}

import { useEffect, useState, type ReactNode } from 'react';
import { message } from 'antd';
import { Power } from 'lucide-react';
import { setPluginEnabled } from '../../api';
import { t } from '../../i18n';
import { EditionBusinessRules } from '../../settingsEdition';
import { useCatalogStore, usePluginStore } from '../../stores';
import { useAgentStore } from '../../stores/agentStore';
import { AgentIcon } from '../agent/AgentIcon';
import { McpIcon } from '../catalog/McpIcon';
import { SkillAvatar } from '../catalog/skillIcons';
import { PluginAvatar } from '../catalog/PluginIconPicker';
import { Blank, IconButton, Page, SearchAction } from '../ui';

interface EnabledItem { id: string; name: string; icon?: ReactNode; disable?: () => Promise<void> }

/** 已启用清单：一眼看完现在能用的能力，悬停可以直接停用。 */
export function EnabledPanel() {
  // 只订阅用到的字段：目录 store 里别的状态变化时这页不必重画
  const catalog = useCatalogStore(state => state.catalog);
  const toggleItem = useCatalogStore(state => state.toggleItem);
  const fetchCatalog = useCatalogStore(state => state.fetchCatalog);
  const installed = usePluginStore(state => state.installed);
  const fetchInstalled = usePluginStore(state => state.fetchInstalled);
  const agentList = useAgentStore(state => state.agents);
  const fetchAgents = useAgentStore(state => state.fetchAgents);
  const updateAgent = useAgentStore(state => state.updateAgent);
  const toggleBuiltinAgent = useAgentStore(state => state.toggleBuiltinAgent);
  const [query, setQuery] = useState('');
  useEffect(() => {
    void fetchInstalled();
    // 这次会话里已经拉过（例如打开过智能体页）就不再请求；本地启停会直接更新这份列表
    if (!useAgentStore.getState().agents.length) void fetchAgents();
  }, [fetchInstalled, fetchAgents]);

  // 智能体的启停在智能体自己的接口上，和智能体页的停用规则一致：团队智能体不在这里停用
  const agents: EnabledItem[] = agentList.filter(agent => agent.is_enabled).map(agent => ({
    id: agent.agent_id, name: agent.name, icon: <AgentIcon agent={agent} size={18} />,
    disable: agent.owner_type === 'user'
      ? async () => { await updateAgent(agent.agent_id, { is_enabled: false }); }
      : agent.owner_type === 'builtin' || agent.owner_type === 'admin'
        ? async () => { await toggleBuiltinAgent(agent.agent_id, false); }
        : undefined,
  }));
  const skills: EnabledItem[] = catalog.skills.filter(item => item.enabled).map(item => ({
    id: item.id, name: item.name, icon: <SkillAvatar icon={item.icon} name={item.name} size={18} />, disable: () => toggleItem('skills', item.id, false),
  }));
  const connectors: EnabledItem[] = catalog.mcp.filter(item => item.enabled).map(item => ({
    id: item.id, name: item.name, icon: <McpIcon id={item.id} icon={item.icon} size={18} />, disable: () => toggleItem('mcp', item.id, false),
  }));
  const plugins: EnabledItem[] = installed.filter(plugin => plugin.enabled !== false).map(plugin => ({
    id: plugin.install_id, name: plugin.name, icon: <PluginAvatar icon={plugin.icon} size={18} />,
    // 管理员统一安装的插件不能由个人停用
    disable: plugin.is_global ? undefined : async () => {
      await setPluginEnabled(plugin.install_id, false);
      await Promise.all([fetchInstalled(true), fetchCatalog()]);
    },
  }));
  const keyword = query.trim().toLowerCase();
  const groups = [
    { label: t('智能体'), items: agents },
    { label: t('技能'), items: skills },
    { label: t('连接器'), items: connectors },
    { label: t('插件'), items: plugins },
  ].map(group => ({ ...group, items: group.items.filter(item => item.name.toLowerCase().includes(keyword)) }))
    .filter(group => group.items.length > 0);

  return <Page title={t('已启用清单')} actions={<SearchAction value={query} onChange={setQuery} />}>
    {groups.map(group => <div key={group.label} className="jx-enabledGroup">
      <span className="jx-setRowLabel">{group.label}</span>
      <ul>
        {group.items.map(item => <li key={item.id} className="jx-revealHost">
          {item.icon}<span className="jx-enabledName" title={item.name}>{item.name}</span>
          {item.disable && <IconButton className="jx-revealSwap" label={t('停用')} icon={<Power />}
            onClick={() => void item.disable?.().catch((error: Error) => message.error(error.message || t('操作失败')))} />}
        </li>)}
      </ul>
    </div>)}
    {groups.length === 0 && <Blank title={keyword ? t('未找到“{name}”', { name: query.trim() }) : t('当前未启用任何项')} />}
    {!keyword && <EditionBusinessRules />}
  </Page>;
}

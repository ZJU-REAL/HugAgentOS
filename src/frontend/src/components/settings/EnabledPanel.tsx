import { useEffect, useState, type ReactNode } from 'react';
import { message } from 'antd';
import { Power } from 'lucide-react';
import { setPluginEnabled } from '../../api';
import { t } from '../../i18n';
import { EditionBusinessRules } from '../../settingsEdition';
import { useCatalogStore, usePluginStore } from '../../stores';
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
  const [query, setQuery] = useState('');
  useEffect(() => { void fetchInstalled(); }, [fetchInstalled]);

  const fromCatalog = (kind: 'agents' | 'skills' | 'mcp'): EnabledItem[] => catalog[kind].filter(item => item.enabled)
    .map(item => ({ id: item.id, name: item.name, disable: () => toggleItem(kind, item.id, false) }));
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
    { label: t('智能体'), items: fromCatalog('agents') },
    { label: t('技能'), items: fromCatalog('skills') },
    { label: t('连接器'), items: fromCatalog('mcp') },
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

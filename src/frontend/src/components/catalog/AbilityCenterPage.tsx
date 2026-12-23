import { useEffect,useState,type ReactNode } from 'react';
import type { DeviceCapabilityKind } from '../../api';
import { useAbilityTab } from '../../routing/subPages';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useDesktopCapabilityStore } from '../../stores/desktopCapabilityStore';
import type { AbilityTabKey } from '../../types';
import { AgentPanel } from '../agent/AgentPanel';
import { DesktopAvailableCapabilities } from '../desktop/DesktopAvailableCapabilities';
import { ABILITY_TABS } from './abilityTabs';
import { McpPage } from './McpPage';
import { PluginsPage } from './PluginsPage';
import { SkillsPage } from './SkillsPage';

/** 用 Record 拿到穷尽性检查：加了类别却忘了加 pane 会在编译期报错。 */
const PANES: Record<AbilityTabKey, () => ReactNode> = {
  agents: () => <AgentPanel />,
  skills: () => <SkillsPage />,
  mcp: () => <McpPage />,
  plugins: () => <PluginsPage />,
};

/** 类别切换在左侧边栏的二级导航上，选中项从路由读取，所以本页不画 Tab 栏。 */
export function AbilityCenterPage() {
  const abilityTab = useAbilityTab();
  // 首次访问才挂载（各自会拉一份列表），挂载后常驻，切回来仍保留滚动位置与列表状态
  const [visited, setVisited] = useState<Set<AbilityTabKey>>(() => new Set([abilityTab]));
  if (!visited.has(abilityTab)) setVisited(new Set(visited).add(abilityTab));
  const partial = useDeploymentModeStore((s) => s.partialCapabilities);
  const dual = useDeploymentModeStore((s) => s.provisionMode === 'dual');
  const load = useDesktopCapabilityStore((s) => s.load);
  useEffect(() => {
    if (!dual) return;
    const kind: DeviceCapabilityKind = abilityTab === 'skills' ? 'skill' : abilityTab === 'plugins' ? 'plugin' : abilityTab === 'mcp' ? 'mcp' : 'agent';
    // 回到窗口才重新拉一次来源标记，不需要定时器
    const refresh = () => { if (document.visibilityState === 'visible') void load(kind, true); };
    refresh();
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [dual, abilityTab, load]);
  if (partial) return <DesktopAvailableCapabilities />;

  return (
    <div className="jx-abilityCenter">
      {ABILITY_TABS.map(({ key }) => (
        <div key={key} className={`jx-abilityCenterPane${abilityTab === key ? ' active' : ''}`} aria-hidden={abilityTab !== key}>
          {visited.has(key) ? PANES[key]() : null}
        </div>
      ))}
    </div>
  );
}

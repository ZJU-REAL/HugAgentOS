import { useEffect, type ReactNode } from 'react';
import { EditionSettingsContent } from '../../settingsEdition';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { useSettingsSection } from '../../routing/subPages';
import { MemoryPage } from '../memory/MemoryPage';
import { ApiKeyPanel } from './ApiKeyPanel';
import { ChannelBotsPanel } from './ChannelBotsPanel';
import { EnabledPanel } from './EnabledPanel';
import { MyChatModesPanel } from './MyChatModesPanel';
import { MyLogsPanel } from './MyLogsPanel';
import { ProfilePanel } from './ProfilePanel';
import { SystemModelPanel } from './SystemModelPanel';
import { SystemServicePanel } from './SystemServicePanel';
import { useSettingsAccess } from './sections';

// 合并前的地址：收藏和旧链接仍然能打开对应的内容
const MERGED: Record<string, string> = { session: 'profile', password: 'profile', evolution: 'memory', ontology: 'enabled' };

const PAGES: Record<string, () => ReactNode> = {
  profile: () => <ProfilePanel />,
  memory: () => <MemoryPage />,
  chatmodes: () => <MyChatModesPanel />,
  enabled: () => <EnabledPanel />,
  apikey: () => <ApiKeyPanel />,
  channels: () => <ChannelBotsPanel />,
  sysmodel: () => <SystemModelPanel />,
  sysservice: () => <SystemServicePanel />,
  mylogs: () => <MyLogsPanel />,
};

/** 设置：二级导航在侧栏，这里只显示当前这一页。 */
export default function SettingsPage() {
  const { sections, ready } = useSettingsAccess();
  const requested = useSettingsSection('profile');
  const active = MERGED[requested] ?? requested;
  const known = sections.some(section => section.id === active);
  useEffect(() => {
    const target = known || !ready ? active : 'profile';
    if (target !== requested) navigateTo(pathForPanel('settings', target), { replace: true });
  }, [active, known, ready, requested]);
  if (!known) return null;
  return PAGES[active]?.() ?? <EditionSettingsContent activeSection={active} />;
}

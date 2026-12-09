import { useEffect, type ReactNode } from 'react';
import { EditionSettingsContent } from '../../settingsEdition';
import { navigateTo } from '../../routing/navigation';
import { useSettingsSection } from '../../routing/subPages';
import { useSettingsDialogStore } from '../../stores/settingsDialogStore';
import { MemoryPage } from '../memory/MemoryPage';
import { ApiKeyPanel } from './ApiKeyPanel';
import { ChannelBotsPanel } from './ChannelBotsPanel';
import { EnabledPanel } from './EnabledPanel';
import { MyChatModesPanel } from './MyChatModesPanel';
import { MyLogsPanel } from './MyLogsPanel';
import { ProfilePanel } from './ProfilePanel';
import { SystemModelPanel } from './SystemModelPanel';
import { SystemServicePanel } from './SystemServicePanel';
import { canonicalSettingsSection } from './sections';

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

/** 设置卡片右侧的一页。 */
export function SettingsSectionContent({ section }: { section: string }) {
  return <>{PAGES[section]?.() ?? <EditionSettingsContent activeSection={section} />}</>;
}

/** 直接打开 `/settings/<页>`（收藏、旧链接、新标签页）：回到首页，在上面打开设置卡片。 */
export default function SettingsPage() {
  const requested = useSettingsSection('');
  useEffect(() => {
    useSettingsDialogStore.getState().show(requested ? canonicalSettingsSection(requested) : null);
    navigateTo('/', { replace: true });
  }, [requested]);
  return null;
}

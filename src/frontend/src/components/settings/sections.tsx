import { useEffect, useState, type ReactElement } from 'react';
import { Bot, Boxes, Brain, KeyRound, ListChecks, Network, ScrollText, SlidersHorizontal, User } from 'lucide-react';
import { getMySystemAccess } from '../../api';
import { t } from '../../i18n';
import { EDITION_SETTINGS_SECTIONS } from '../../settingsEdition';
import { useAuthStore, useEditionStore } from '../../stores';

export interface SettingsSection { id: string; label: string; icon: ReactElement }

// 合并前的页名：收藏和旧链接仍然能打开对应的内容
const MERGED: Record<string, string> = { session: 'profile', password: 'profile', evolution: 'memory', ontology: 'enabled' };
export function canonicalSettingsSection(id: string): string {
  return MERGED[id] ?? id;
}

/** 设置卡片左栏的分组；版本专属页（团队、提示词）放进「账号与接入」。 */
export type SettingsGroup = 'personal' | 'access' | 'system';
const GROUP_OF: Record<string, SettingsGroup> = {
  profile: 'personal', memory: 'personal', chatmodes: 'personal', enabled: 'personal',
  sysmodel: 'system', sysservice: 'system', mylogs: 'system',
};
export function settingsGroupOf(id: string): SettingsGroup {
  return GROUP_OF[id] ?? 'access';
}
export function settingsGroupLabel(group: SettingsGroup): string {
  return group === 'personal' ? t('个人') : group === 'system' ? t('系统') : t('账号与接入');
}

/** 搜索设置时，除了页名还能按页里的设置项找到它。 */
export function settingsKeywords(id: string): string[] {
  switch (id) {
    case 'profile': return [t('外观'), t('侧边栏'), t('语言'), t('头像'), t('用户名'), t('密码'), t('退出登录')];
    case 'memory': return [t('学习设置'), t('关于你')];
    case 'apikey': return [t('API 密钥')];
    case 'sysmodel': return [t('模型')];
    default: return [];
  }
}

// 每次打开设置卡片都要这份清单，同一个账号只探测一次
const accessProbes = new Map<string, Promise<boolean>>();
function probeSystemAccess(userId: string): Promise<boolean> {
  let probe = accessProbes.get(userId);
  if (!probe) {
    probe = getMySystemAccess().then(info => !!info.allowed).catch(() => { accessProbes.delete(userId); return false; });
    accessProbes.set(userId, probe);
  }
  return probe;
}

/** 社区版实例的模型和外部服务配置权限；探测完之前是 undefined。 */
function useSystemAccess(): boolean | undefined {
  const isCE = useEditionStore(s => s.edition === 'ce');
  const loaded = useEditionStore(s => s.loaded);
  const userId = useAuthStore(s => s.authUser?.user_id);
  const [probed, setProbed] = useState<{ userId: string; allowed: boolean }>();
  useEffect(() => {
    let live = true;
    if (loaded && isCE && userId) void probeSystemAccess(userId).then(allowed => { if (live) setProbed({ userId, allowed }); });
    return () => { live = false; };
  }, [isCE, loaded, userId]);
  if (!loaded) return undefined;
  if (!isCE) return false;
  return probed && probed.userId === userId ? probed.allowed : undefined;
}

/** 当前账号能打开的设置页，顺序就是设置卡片左栏里的顺序。`ready` 为假时权限还在探测，
 *  模型、外部服务这些页可能稍后才出现。 */
export function useSettingsAccess(): { sections: SettingsSection[]; ready: boolean } {
  const user = useAuthStore(s => s.authUser);
  const isCE = useEditionStore(s => s.loaded && s.edition === 'ce');
  const multiTenancy = useEditionStore(s => !s.loaded || !!s.features.multi_tenancy);
  const systemAccess = useSystemAccess();
  const sections: Array<SettingsSection | false> = [
    { id: 'profile', label: t('个人设置'), icon: <User /> },
    (user?.can_use_memory !== false || user?.can_use_evolution !== false) && { id: 'memory', label: t('记忆管理'), icon: <Brain /> },
    user?.can_manage_chat_modes === true && { id: 'chatmodes', label: t('模式选择'), icon: <SlidersHorizontal /> },
    { id: 'enabled', label: t('已启用清单'), icon: <ListChecks /> },
    ...(multiTenancy || systemAccess ? EDITION_SETTINGS_SECTIONS : []),
    user?.can_use_api_key === true && { id: 'apikey', label: 'API-Key', icon: <KeyRound /> },
    user?.can_create_channel_bot === true && { id: 'channels', label: t('我的机器人'), icon: <Bot /> },
    !!systemAccess && { id: 'sysmodel', label: t('模型'), icon: <Boxes /> },
    !!systemAccess && { id: 'sysservice', label: t('外部服务'), icon: <Network /> },
    isCE && { id: 'mylogs', label: t('我的日志'), icon: <ScrollText /> },
  ];
  return { sections: sections.filter((section): section is SettingsSection => !!section), ready: systemAccess !== undefined };
}

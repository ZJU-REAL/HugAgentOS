import { useEffect, useState } from 'react';
import { Button, Input, Modal, Segmented, Switch, message } from 'antd';
import { Pencil } from 'lucide-react';
import { getMyProfile, updateMyProfile } from '../../api';
import { getLang, setLang, t, type Lang } from '../../i18n';
import { editionMembershipNames } from '../../settingsEdition';
import { useAuthStore, useEditionStore, useUIStore } from '../../stores';
import { useRunMonitorOpenByDefault, useRunMonitorStore } from '../../stores/runMonitorStore';
import { IconButton, Page } from '../ui';
import { AvatarPicker } from './AvatarPicker';
import { LogoutButton } from './LogoutButton';
import { PasswordManagementPanel } from './PasswordManagementPanel';
import { SetRow } from './SetRow';
import { SidebarLayoutSetting } from './SidebarLayoutSetting';
import type { ThemeMode } from '../../theme';
import { PreviewChoices, type PreviewChoice } from './PreviewChoices';

const NAME_MAX = 32;

interface AccountAbilities {
  /** 单位统一管理的账号，名字由身份源决定，后端也会拒绝修改 */
  canRename: boolean;
  /** 用自己的密码登录的本地账号；OA / 单点登录建的账号密码是随机的，不给改 */
  canChangePassword: boolean;
}

function useAccountAbilities(): AccountAbilities {
  const userId = useAuthStore(s => s.authUser?.user_id);
  // 旧版服务端不返回 can_change_password：沿用原来只在开源版显示的规则
  const isCE = useEditionStore(s => s.loaded && s.edition === 'ce');
  const [abilities, setAbilities] = useState<{ canRename: boolean; canChangePassword?: boolean }>({ canRename: false, canChangePassword: false });
  useEffect(() => {
    if (!userId) return;
    let alive = true;
    getMyProfile()
      .then(profile => { if (alive) setAbilities({ canRename: profile.auth_source !== 'external', canChangePassword: profile.can_change_password }); })
      .catch(() => { if (alive) setAbilities({ canRename: true, canChangePassword: false }); });
    return () => { alive = false; };
  }, [userId]);
  return { canRename: abilities.canRename, canChangePassword: abilities.canChangePassword ?? isCE };
}

function ProfileName({ editable }: { editable: boolean }) {
  const { authUser, setAuthUser } = useAuthStore();
  const [draft, setDraft] = useState<string | null>(null);
  const [problem, setProblem] = useState('');
  const [saving, setSaving] = useState(false);
  const name = authUser?.nickname || authUser?.real_name || authUser?.username || t('未登录');

  const save = async () => {
    const next = (draft ?? '').trim();
    if (!next) { setProblem(t('用户名不能为空')); return; }
    if (next === authUser?.nickname) { setDraft(null); return; }
    setSaving(true);
    try {
      const updated = await updateMyProfile({ nickname: next });
      if (authUser) setAuthUser({ ...authUser, nickname: updated.nickname ?? next, real_name: updated.real_name ?? authUser.real_name });
      setDraft(null);
    } catch (error) {
      setProblem((error as Error).message || t('更新失败'));
    } finally {
      setSaving(false);
    }
  };

  if (draft !== null) {
    return <div className="jx-profileEdit">
      <div className="jx-setInline">
        <Input autoFocus value={draft} maxLength={NAME_MAX} aria-label={t('用户名')} status={problem ? 'error' : undefined} disabled={saving}
          onChange={event => { setDraft(event.target.value); setProblem(''); }} onPressEnter={() => void save()}
          onKeyDown={event => { if (event.key === 'Escape') setDraft(null); }} />
        <Button type="primary" size="small" loading={saving} onClick={() => void save()}>{t('保存')}</Button>
        <Button type="text" size="small" disabled={saving} onClick={() => setDraft(null)}>{t('取消')}</Button>
      </div>
      {problem && <span className="jx-setError">{problem}</span>}
    </div>;
  }
  const groups = [...new Set([authUser?.department, ...editionMembershipNames(authUser)].filter(Boolean))];
  return <div className="jx-profileName">
    <h1>{name}{editable && authUser && <IconButton label={t('修改用户名')} icon={<Pencil />}
      onClick={() => { setProblem(''); setDraft(authUser.nickname || authUser.real_name || ''); }} />}</h1>
    <span>{[authUser?.username, groups.join(t('、'))].filter(Boolean).join(t('，'))}</span>
  </div>;
}

/** 个人设置：名字、头像、界面偏好、密码和退出都在这一页。 */
export function ProfilePanel() {
  const monitorOpen = useRunMonitorOpenByDefault();
  const setMonitorOpen = useRunMonitorStore(s => s.setUserPref);
  const { canRename, canChangePassword } = useAccountAbilities();
  const [changingPassword, setChangingPassword] = useState(false);
  const closePassword = () => setChangingPassword(false);
  return <Page width="set" className="jx-profilePage">
    <div className="jx-profileHead"><AvatarPicker /><ProfileName editable={canRename} /></div>
    <SetRow label={t('外观')}><ThemeSetting /></SetRow>
    <SetRow label={t('侧边栏')}><SidebarLayoutSetting /></SetRow>
    <SetRow label={t('语言')}>
      <Segmented value={getLang()} options={[{ value: 'zh-CN', label: t('简体中文') }, { value: 'en', label: 'English' }]}
        onChange={value => setLang(value as Lang)} />
    </SetRow>
    <SetRow label={t('打开对话时')}>
      <label className="jx-setInline"><Switch size="small" checked={monitorOpen} onChange={setMonitorOpen} />{t('展开运行监控')}</label>
    </SetRow>
    {canChangePassword && <SetRow label={t('密码')}>
      <Button size="small" onClick={() => setChangingPassword(true)}>{t('修改密码')}</Button>
      <Modal open={changingPassword} title={t('修改密码')} width={420} centered destroyOnHidden footer={null} onCancel={closePassword}>
        <PasswordManagementPanel onChanged={() => { closePassword(); message.success(t('密码已修改，下次登录请使用新密码')); }} onCancel={closePassword} />
      </Modal>
    </SetRow>}
    <SetRow label={t('登录')}><LogoutButton /></SetRow>
  </Page>;
}

const pane = (tone: 'light' | 'dark') => <span className={`jx-previewPane jx-previewPane--${tone}`}>
  <span className="jx-previewNav"><i /><i /><i /><i /></span>
  <span className="jx-previewBody"><i /><i /><i /></span>
</span>;

function ThemeSetting() {
  const { themeMode, setThemeMode } = useUIStore();
  const choices: PreviewChoice<ThemeMode>[] = [
    { value: 'light', label: t('浅色'), preview: pane('light') },
    { value: 'dark', label: t('深色'), preview: pane('dark') },
    { value: 'system', label: t('跟随系统'), preview: <>{pane('light')}{pane('dark')}</> },
  ];
  return <PreviewChoices name="theme-mode" legend={t('外观')} value={themeMode} choices={choices} onChange={setThemeMode} />;
}

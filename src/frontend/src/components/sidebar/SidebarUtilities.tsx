import { useState } from 'react';
import { Dropdown, message, type MenuProps } from 'antd';
import { ArrowDownToLine, BookOpen, CircleQuestionMark, Download, LogOut, Megaphone, MessageSquare, RefreshCw, ServerCog, Settings } from 'lucide-react';
import { getApiUrl } from '../../api';
import { clientDownloadTarget, latestClientDownloadUrl } from '../../desktop/clientDownload';
import { desktopMenuActionUrl } from '../../desktop/desktopBridge';
import { useDesktopUpdateStatus } from '../../desktop/useDesktopUpdateStatus';
import { HELP_DOCUMENTATION_URL, IS_COMMUNITY_EDITION_BUILD } from '../../edition';
import { FeedbackModal } from '../../feedbackEdition';
import { usePageConfig } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { useAuthStore, useChatStore } from '../../stores';
import { useCapabilitySyncStore } from '../../stores/capabilitySyncStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { resolveAvatarUrl } from '../../utils/avatar';
import { confirmDanger } from '../ui';
import type { SidebarProps } from './sidebarTypes';

type UtilitiesProps = Pick<SidebarProps, 'onSetPanel'> & { expanded?: boolean };

/** Help and account. They close the module rail, or form the last row of a full-width sidebar. */
export function SidebarUtilities({ onSetPanel, expanded = false }: UtilitiesProps) {
  return <div className={`jx-sideFooter${expanded ? ' jx-sideFooter--row' : ''}`}>
    <HelpMenu onSetPanel={onSetPanel} />
    <AccountMenu onSetPanel={onSetPanel} expanded={expanded} />
  </div>;
}

async function downloadClient() {
  const target = clientDownloadTarget(navigator.userAgent, navigator.platform, navigator.maxTouchPoints);
  if (!target) { message.info(t('无法识别当前系统，请使用 Windows、macOS 或 Linux 浏览器下载')); return; }
  try {
    const url = await latestClientDownloadUrl(target, getApiUrl());
    if (url) window.location.href = url;
    else message.info(t('当前系统暂无已发布的客户端'));
  } catch {
    message.error(t('获取客户端下载地址失败，请稍后重试'));
  }
}

export function HelpMenu({ onSetPanel }: Pick<SidebarProps, 'onSetPanel'>) {
  const isDesktop = useDeploymentModeStore(s => s.isDesktop);
  const update = useDesktopUpdateStatus();
  const sync = useCapabilitySyncStore();
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const ee = !IS_COMMUNITY_EDITION_BUILD;
  const dot = <i className="jx-navDot" />;
  const pending: NonNullable<MenuProps['items']> = [
    ...(update?.available_version ? [{
      key: 'update', icon: <ArrowDownToLine />, label: t('更新到 {version}', { version: update.available_version }), extra: dot, disabled: update.busy,
      onClick: () => { window.location.href = desktopMenuActionUrl('check_update'); },
    }] : []),
    ...(sync.pending ? [{
      key: 'sync', icon: <RefreshCw />, label: t('同步云端能力'), extra: dot, disabled: sync.busy, onClick: () => { void sync.run(); },
    }] : []),
  ];
  const items: MenuProps['items'] = [
    ...pending,
    ...(pending.length ? [{ type: 'divider' as const }] : []),
    ...(ee ? [{ key: 'feedback', icon: <MessageSquare />, label: t('问题反馈'), onClick: () => setFeedbackOpen(true) }] : []),
    { key: 'manual', icon: <BookOpen />, label: ee ? t('操作手册') : t('官方文档'), onClick: () => { window.open(HELP_DOCUMENTATION_URL, '_blank', 'noopener,noreferrer'); } },
    ...(ee ? [{ key: 'docs', icon: <Megaphone />, label: t('更新记录'), onClick: () => onSetPanel('docs') }] : []),
    ...(ee && !isDesktop ? [{
      key: 'download', icon: <Download />, label: t('下载客户端'), disabled: downloading,
      onClick: () => { setDownloading(true); void downloadClient().finally(() => setDownloading(false)); },
    }] : []),
  ];
  return <>
    <Dropdown menu={{ items }} trigger={['click']} placement="topRight" classNames={{ root: 'jx-sideMenu' }}>
      <button type="button" className="jx-moduleButton" aria-label={t('帮助')} title={t('帮助')}>
        <CircleQuestionMark />{pending.length > 0 && dot}
      </button>
    </Dropdown>
    {ee && <FeedbackModal open={feedbackOpen} onClose={() => setFeedbackOpen(false)} />}
  </>;
}

/** The signed-in account: name, settings, admin console and sign-out. */
export function AccountMenu({ onSetPanel, expanded }: UtilitiesProps) {
  const user = useAuthStore(s => s.authUser);
  const doLogout = useAuthStore(s => s.doLogout);
  const [open, setOpen] = useState(false);
  const title = usePageConfig('texts.dialog_logout_confirm_title', t('退出登录？'));
  const content = usePageConfig('texts.dialog_logout_confirm_content', '');
  const okText = usePageConfig('texts.dialog_logout_confirm_ok', t('退出'));
  const name = user?.nickname || user?.real_name || user?.username || t('用户');
  const avatar = <span className="jx-sideAvatar" aria-hidden="true">{user?.avatar_url ? <img src={resolveAvatarUrl(user.avatar_url)} alt="" /> : name.slice(0, 1).toUpperCase()}</span>;
  const canManage = !IS_COMMUNITY_EDITION_BUILD && !!user?.can_system_config;
  const logout = () => {
    // Let the dropdown exit before presenting the dialog. Chromium can otherwise composite both in one frame and flash.
    setOpen(false);
    const { sendingChatIds, remoteRunningChatIds } = useChatStore.getState();
    const running = new Set([...sendingChatIds, ...remoteRunningChatIds]).size;
    window.setTimeout(() => confirmDanger({
      title, okText, onOk: doLogout,
      content: running ? t('{n} 个任务将在云端继续运行。', { n: running }) : content,
    }), 100);
  };
  const items: MenuProps['items'] = [
    { key: 'settings', icon: <Settings />, label: t('设置'), onClick: () => onSetPanel('settings') },
    ...(canManage ? [{ key: 'console', icon: <ServerCog />, label: t('管理后台'), onClick: () => { window.location.href = '/config'; } }] : []),
    { type: 'divider' },
    { key: 'logout', icon: <LogOut />, label: t('退出登录'), onClick: logout },
  ];
  return <Dropdown open={open} onOpenChange={setOpen} menu={{ items }} trigger={['click']} placement="topLeft" classNames={{ root: 'jx-sideMenu' }}
    popupRender={menu => <div className="jx-accountMenu">
      <header>{avatar}<span><b>{name}</b>{user?.department && <small>{user.department}</small>}</span></header>
      {menu}
    </div>}>
    <button type="button" className={expanded ? 'jx-sideUser' : 'jx-moduleButton'} aria-label={t('用户菜单')} title={expanded ? undefined : name}>
      {avatar}{expanded && <span>{name}</span>}
    </button>
  </Dropdown>;
}

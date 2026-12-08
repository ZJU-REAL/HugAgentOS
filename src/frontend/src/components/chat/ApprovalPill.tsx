import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Dropdown } from 'antd';
import { Check, ChevronDown, Eye, FolderCog, Shield, ShieldCheck, Zap } from 'lucide-react';
import { getToolApprovalMode, peekToolApprovalMode, setToolApprovalMode, type ToolApprovalMode } from '../../api';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import LocalPermissionsModal from './LocalPermissionsModal';

const APPROVAL_META: Record<ToolApprovalMode, { icon: ReactNode; label: string; desc: string }> = {
  ask: { icon: <Eye />, label: t('逐项确认'), desc: t('写入文件、操作本机或执行命令前均需确认') },
  auto: { icon: <ShieldCheck />, label: t('仅确认重要操作'), desc: t('写入操作自动放行，删除等高风险操作仍需确认') },
  full: { icon: <Zap />, label: t('全部允许'), desc: t('所有工具调用一律不再询问') },
};
const APPROVAL_ORDER: ToolApprovalMode[] = ['ask', 'auto', 'full'];

/**
 * 工具执行权限档。网页端与桌面端共用（桌面端的本机策略由后端按它翻译），
 * 桌面本机模式下菜单底部多一个授权目录入口。
 */
export default function ApprovalPill() {
  const isDesktop = useDeploymentModeStore((s) => s.isDesktop);
  const localReady = useDeploymentModeStore((s) => s.localReady);
  const activeLocal = useDeploymentModeStore((s) => s.activeLocal);
  const provisionMode = useDeploymentModeStore((s) => s.provisionMode);
  // 只用来决定要不要露出「授权目录」入口：混合架构下本机执行面常驻，同样需要它。
  const localCapable = isDesktop && (activeLocal || provisionMode === 'dual');
  const [approval, setApproval] = useState<ToolApprovalMode | null>(peekToolApprovalMode);
  const [permOpen, setPermOpen] = useState(false);
  const [approvalOpen, setApprovalOpen] = useState(false);

  const [saving, setSaving] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  /** 没保存上的那一档，点重试再存一次 */
  const [failed, setFailed] = useState<ToolApprovalMode | null>(null);
  const requestVersion = useRef(0);
  const saveInFlight = useRef(false);

  useEffect(() => {
    if (saveInFlight.current) return;
    // Keep the last confirmed preset on screen while re-checking; a failed
    // re-check still clears it below.
    setApproval(peekToolApprovalMode());
    setLoadFailed(false);
    let cancelled = false;
    const version = ++requestVersion.current;
    getToolApprovalMode()
      .then((mode) => {
        if (cancelled || version !== requestVersion.current) return;
        setApproval(mode);
        setLoadFailed(false);
      })
      .catch(() => {
        if (cancelled || version !== requestVersion.current) return;
        setApproval(null);
        setLoadFailed(true);
      });
    return () => { cancelled = true; };
  }, [localReady]);

  const applyApproval = async (mode: ToolApprovalMode) => {
    if (saveInFlight.current) return;
    saveInFlight.current = true;
    const version = ++requestVersion.current;
    setSaving(true);
    setFailed(null);
    try {
      await setToolApprovalMode(mode);
      if (version !== requestVersion.current) return;
      setApproval(mode);
      setLoadFailed(false);
    } catch {
      if (version !== requestVersion.current) return;
      // Either backend may have saved already. Never show the old preset as if
      // it described both backends; the user can retry any choice from the menu.
      setApproval(null);
      setLoadFailed(true);
      setFailed(mode);
    } finally {
      saveInFlight.current = false;
      setSaving(false);
    }
  };

  const label = saving ? t('正在保存权限…')
    : approval ? APPROVAL_META[approval].label
      : failed ? t('权限设置失败') : loadFailed ? t('权限未同步') : t('正在读取权限…');

  const items = [
    ...APPROVAL_ORDER.map((mode) => ({
      key: mode,
      icon: APPROVAL_META[mode].icon,
      label: <span title={APPROVAL_META[mode].desc}>{APPROVAL_META[mode].label}</span>,
      extra: approval === mode ? <Check /> : undefined,
      onClick: () => applyApproval(mode),
    })),
    ...(localCapable ? [
      { type: 'divider' as const },
      { key: 'local', icon: <FolderCog />, label: t('本机权限设置'), onClick: () => setPermOpen(true) },
    ] : []),
  ];

  return <>
    {failed && !saving && <Button size="small" onClick={() => void applyApproval(failed)}>{t('重试')}</Button>}
    <Dropdown disabled={saving} trigger={['click']} placement="topLeft" onOpenChange={setApprovalOpen} menu={{ items }}>
      <button type="button" disabled={saving} aria-busy={saving}
        className={`jx-composerChip jx-approvalPillBtn${approvalOpen ? ' open' : ''}${failed ? ' is-error' : ''}`}
        title={approval ? APPROVAL_META[approval].desc : label}
        aria-label={t('工具执行权限：{label}，点击切换', { label })}>
        <Shield /><span className="jx-composerChip-label">{label}</span><ChevronDown className="jx-chevron" />
      </button>
    </Dropdown>
    {localCapable && <LocalPermissionsModal open={permOpen} onClose={() => setPermOpen(false)} />}
  </>;
}

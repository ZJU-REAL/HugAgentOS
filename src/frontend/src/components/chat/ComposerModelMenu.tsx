import { useEffect, useMemo, useRef, useState } from 'react';
import { Dropdown } from 'antd';
import { ChevronDown, Lock, Sparkles } from 'lucide-react';
import { useChatStore, useChatModeStore, useModelCapabilitiesStore } from '../../stores';
import { defaultChatMode, isRouterMode } from '../../stores/chatModeStore';
import { projectOverviewId, type ThinkingEffort } from '../../stores/chatStore';
import { selectedReasoningPolicy, thinkingLevels, normalizeThinkingEffort } from '../../utils/reasoningEffort';
import { t } from '../../i18n';
import { useModelMenuBounds } from './useModelMenuBounds';
import { Menu, MenuGroup, MenuItem } from './menu';
import { effortLabels } from '../../constants/models';

/**
 * 模型、思考强度、模式合在一个菜单里。
 *
 * 模式决定工具面和提示词，可以锁定思考强度；「智能路由」每轮替用户挑模式，不动思考强度。
 * 没有「模式切换」权限时只能用管理员设的默认模式（服务端每轮也会换成它）。
 */
export default function ComposerModelMenu() {
  const chatMode = useChatStore((s) => s.chatMode);
  const setChatMode = useChatStore((s) => s.setChatMode);
  const modeSlug = useChatStore((s) => s.modeSlug);
  const setModeSlug = useChatStore((s) => s.setModeSlug);
  const isDraft = useChatStore((s) => !s.store.chats[s.currentChatId]);
  const projectOverview = useChatStore((s) => !!projectOverviewId(s.store.chats[s.currentChatId]));
  const { modes, fetchModes, defaultSlug, canSwitch, loaded: policyLoaded, modeOf } = useChatModeStore();
  const { capabilities, selectedModelProviderId, setSelectedModelProviderId } = useModelCapabilitiesStore();
  const models = capabilities.user_selectable_models;

  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const bounds = useModelMenuBounds(rootRef, open, projectOverview);

  useEffect(() => { void fetchModes(); }, [fetchModes]);
  // 还没落记录的草稿（新对话、首条消息前）：策略一到就换成本人的默认模式。
  useEffect(() => {
    if (policyLoaded && isDraft) setModeSlug(defaultSlug);
  }, [policyLoaded, isDraft, defaultSlug, setModeSlug]);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.preventDefault(); setOpen(false); } };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);

  const effortLocked = modeOf(modeSlug).effort_locked || chatMode === 'turbo';
  const modelPickable = capabilities.user_model_switch_enabled && models.length > 0;
  const policy = selectedReasoningPolicy(capabilities, selectedModelProviderId);
  const efforts = useMemo<{ key: ThinkingEffort; label: string }[]>(() => [
    { key: 'fast', label: t('快速') },
    ...(policy.supports_reasoning_effort
      ? thinkingLevels(policy).map(({ key }) => ({
        key, label: key === 'max' && !policy.reasoning_effort_configured ? t('超高') : t(effortLabels[key]).replace(/^.*·\s*/, ''),
      }))
      : [{ key: 'medium' as const, label: t('思考') }]),
  ], [policy]);
  // 模型不支持多档时，high/max 一律按「思考」显示，避免报出一个后端并不会照做的档位
  const effort = effortLocked ? 'fast' : normalizeThinkingEffort(chatMode, policy) as ThinkingEffort;
  useEffect(() => {
    if (!effortLocked && effort !== chatMode) setChatMode(effort);
  }, [effortLocked, effort, chatMode, setChatMode]);

  const model = modelPickable
    ? models.find((m) => m.provider_id === selectedModelProviderId) || models.find((m) => m.is_default) || models[0]
    : undefined;
  const shownSlug = canSwitch ? modeSlug : defaultSlug;
  const mode = modes.find((m) => m.slug === shownSlug) || defaultChatMode(modes);
  // 只有一条可执行的模式时没有可选的，不列出来（智能路由也无从可选）。
  const hasModes = modes.filter((m) => !isRouterMode(m)).length > 1;
  const effortLabel = efforts.find((item) => item.key === effort)?.label ?? efforts[0].label;

  const pickMode = (slug: string) => {
    setOpen(false);
    if (slug === modeSlug) return;
    const next = modes.find((m) => m.slug === slug);
    setModeSlug(slug);
    // 换模式就跟着切到它的默认思考强度；智能路由仍听用户选的档位。
    if (next && !isRouterMode(next)) setChatMode(next.default_effort);
  };

  const label = model?.display_name ?? (effortLocked ? mode.name : effortLabel);
  const aside = model ? (effortLocked ? mode.name : effortLabel) : undefined;
  const description = aside ? `${label} · ${aside}` : label;

  return <div className="jx-modelEffort" ref={rootRef}>
    <Dropdown open={open} onOpenChange={setOpen} trigger={['click']} transitionName="" destroyOnHidden
      placement={bounds.below ? 'bottomRight' : 'topRight'} autoAdjustOverflow={false}
      styles={{ root: bounds.popupStyle }}
      popupRender={() => <Menu label={t('模型、思考和模式')} className="jx-modelMenu">
        <div className="jx-menuScroll" style={{ maxHeight: bounds.height - 12 }}>
          {model && <>
            <MenuGroup>{t('模型')}</MenuGroup>
            {models.map((item) => <MenuItem key={item.provider_id} label={item.display_name} title={item.model_name || item.provider}
              checked={item.provider_id === model.provider_id}
              onClick={() => { setSelectedModelProviderId(item.provider_id); setOpen(false); }} />)}
          </>}
          <MenuGroup>{t('思考')}</MenuGroup>
          {effortLocked
            ? <MenuItem label={effortLabel} extra={<Lock aria-label={t('该模式锁定了思考强度')} />} disabled onClick={() => {}} />
            : <div className="jx-effortSeg" role="radiogroup" aria-label={t('思考强度')}>
              {efforts.map((item) => <button key={item.key} type="button" className="jx-effortSeg-item" role="radio" aria-checked={item.key === effort}
                onClick={() => setChatMode(item.key)}>{item.label}</button>)}
            </div>}
          {hasModes && <>
            <MenuGroup>{t('模式')}</MenuGroup>
            {canSwitch
              ? modes.map((item) => <MenuItem key={item.slug} label={item.name} title={item.description}
                extra={item.is_private ? t('我的') : undefined} checked={item.slug === mode.slug} onClick={() => pickMode(item.slug)} />)
              : <MenuItem label={mode.name} extra={<Lock aria-label={t('由管理员设置')} />} disabled onClick={() => {}} />}
          </>}
        </div>
      </Menu>}>
      <button type="button" className={`jx-composerChip jx-modelEffortBtn${open ? ' open' : ''}`} aria-haspopup="menu" aria-expanded={open}
        title={description} aria-label={t('切换模型与思考强度')} aria-description={description}>
        <Sparkles className="jx-modelEffortCompactIcon" />
        <span className="jx-composerChip-label">{label}</span>
        {aside && <span className="jx-modelEffortAside">{aside}</span>}
        <ChevronDown className="jx-chevron" />
      </button>
    </Dropdown>
  </div>;
}

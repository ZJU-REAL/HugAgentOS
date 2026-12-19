import { useEffect, useMemo, useState, useRef } from 'react';
import { Button, Select, message, Input, Popover } from 'antd';
import { X, Image, Pencil } from 'lucide-react';
import { useModelCapabilitiesStore } from '../../../stores';
import { normalizeThinkingEffort, selectedReasoningPolicy, thinkingLevels } from '../../../utils/reasoningEffort';
import { EmailConnect } from '../../settings/EmailConnect';
import { FrameTop, IconButton, Page } from '../../ui';
import { PersonalHeartbeat } from '../scheduling/PersonalHeartbeat';
import { PersonalMemory } from '../workspace/PersonalMemory';
import { personalApi, errorText, type PersonalAgent, type PersonalMonitor } from '../api';
import { t } from '../../../i18n';
import { AVATAR_PRESETS, presetOf, resizeAvatar } from '../shared/avatarPresets';
import { DEFAULT_AGENT_NAME, MAX_NAME_LENGTH, DEFAULT_CONCURRENCY, MAX_CONCURRENCY } from '../../../constants/personalAgent';
import { PersonalCapabilities } from './PersonalCapabilities';
import { SettingField } from './SettingField';
import { effortLabels } from '../../../constants/models';

export type SettingsTab = 'settings' | 'heartbeat' | 'memory';

interface PersonalSettingsProps {
  tab: SettingsTab;
  onTab: (tab: SettingsTab) => void;
  monitor: PersonalMonitor;
  agent: PersonalAgent;
  name: string;
  onClose: () => void;
  onChange: () => Promise<void>;
  onChannels: () => void;
  /** Back to the conversation, to tell the agent something. */
  onTalk: () => void;
}

function timezones(current?: string) {
  const all = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : [];
  return [...new Set([current, ...all].filter(Boolean) as string[])].map(value => ({ value, label: value.replace(/_/g, ' ') }));
}

/** The agent's settings, reminders and memory, in the place of its conversation. */
export function PersonalSettings({ tab, onTab, monitor, agent, name, onClose, onChange, onChannels, onTalk }: PersonalSettingsProps) {
  // The memory view puts its own tabs at the right end of the top bar.
  const [tools, setTools] = useState<HTMLElement | null>(null);
  async function save(patch: Record<string, unknown>) {
    try { await personalApi.settings(patch); await onChange(); }
    catch (exc) { message.error(errorText(exc)); }
  }
  const tabs: [SettingsTab, string][] = [['settings', t('设置')], ...(monitor.heartbeat ? [['heartbeat', t('提醒')] as [SettingsTab, string]] : []), ['memory', t('记忆')]];
  return <section className="pa-panel pa-panel--settings" aria-label={t('{name} 设置', { name })}>
    <FrameTop mobileHeader>
      <button type="button" className="pa-bare pa-title-link" onClick={onClose}>{name}</button>
      <div className="pa-tabs" role="tablist">{tabs.map(([key, label]) => <Button key={key} type="text" size="small" role="tab" aria-selected={key === tab} className={key === tab ? 'is-on' : ''} onClick={() => onTab(key)}>{label}</Button>)}</div>
      <span className="pa-grow" />
      <span ref={setTools} className="pa-tabs" />
      <IconButton label={t('关闭设置')} icon={<X />} onClick={onClose} />
    </FrameTop>
    {tab === 'memory' ? <PersonalMemory status={monitor.file_memory} tools={tools} name={name} onTalk={onTalk} />
      : <div className="pa-scroll"><Page width="set">
        {tab === 'heartbeat' && monitor.heartbeat ? <PersonalHeartbeat heartbeat={monitor.heartbeat} name={name} save={save} onChange={onChange} onEmail={() => onTab('settings')} onChannels={onChannels} />
          : <><AgentIdentity agent={agent} save={save} /><PersonalCapabilities agent={agent} name={name} onChange={onChange} /><hr className="pa-rule" /><RunSettings agent={agent} save={save} onChange={onChange} /></>}
      </Page></div>}
  </section>;
}

function RunSettings({ agent, save, onChange }: { agent: PersonalAgent; save: (patch: Record<string, unknown>) => Promise<void>; onChange: () => Promise<void> }) {
  const zones = useMemo(() => timezones(agent.config.timezone), [agent.config.timezone]);
  const models = useModelCapabilitiesStore(s => s.capabilities);
  useEffect(() => { if (!useModelCapabilitiesStore.getState().loaded) void useModelCapabilitiesStore.getState().fetchCapabilities(); }, []);
  const modelOptions = [{ value: '', label: t('跟随系统') }, ...(models.user_model_switch_enabled ? models.user_selectable_models.map(item => ({ value: item.provider_id, label: item.display_name || item.model_name })) : [])];
  const policy = selectedReasoningPolicy(models, agent.config.model_provider_id || null);
  const effort = normalizeThinkingEffort(agent.config.thinking_effort || 'fast', policy);
  const efforts = [{ value: 'fast', label: t('快速') }, ...(policy.supports_reasoning_effort ? thinkingLevels(policy).map(({ key }) => ({ value: key, label: t(effortLabels[key]) })) : [{ value: 'medium', label: t('思考') }])];
  return <div className="pa-set-group">
    <SettingField label={t('模型')}>
      <Select aria-label={t('模型')} popupMatchSelectWidth={false} value={agent.config.model_provider_id || ''} disabled={modelOptions.length < 2} options={modelOptions}
        onChange={value => void save({ model_provider_id: value, thinking_effort: normalizeThinkingEffort(agent.config.thinking_effort || 'fast', selectedReasoningPolicy(models, value || null)) })} />
      <Select aria-label={t('思考程度')} popupMatchSelectWidth={false} value={effort} options={efforts} onChange={value => void save({ thinking_effort: value })} />
    </SettingField>
    <SettingField label={t('并发任务')}>
      <Select aria-label={t('同时执行的任务数')} value={agent.config.concurrency || DEFAULT_CONCURRENCY} options={Array.from({ length: MAX_CONCURRENCY }, (_, index) => ({ value: index + 1, label: String(index + 1) }))}
        onChange={value => void save({ concurrency: value })} />{t('个')}
    </SettingField>
    <SettingField label={t('时区')}><Select aria-label={t('时区')} showSearch optionFilterProp="label" popupMatchSelectWidth={false} value={agent.config.timezone} options={zones} onChange={value => void save({ timezone: value })} /></SettingField>
    <SettingField label={t('邮箱')}><EmailConnect target="cloud" onChange={() => void onChange()} /></SettingField>
    <SettingField label={t('我的空间')}>{t('可读写')}</SettingField>
  </div>;
}

function AgentIdentity({ agent, save }: { agent: PersonalAgent; save: (patch: Record<string, unknown>) => Promise<void> }) {
  const name = agent.config.name || DEFAULT_AGENT_NAME;
  const [draft, setDraft] = useState<string>();
  const [problem, setProblem] = useState('');
  const [picking, setPicking] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const current = presetOf(agent.config.avatar)?.id;

  async function upload(file?: File) {
    if (input.current) input.current.value = '';
    if (!file) return;
    if (!file.type.startsWith('image/')) { setProblem(t('请选择图片文件')); return; }
    try { const avatar = await resizeAvatar(file); setProblem(''); setPicking(false); await save({ avatar }); }
    catch { setProblem(t('无法读取该图片')); }
  }
  async function rename() {
    const next = draft?.trim();
    setDraft(undefined);
    if (next !== undefined && next !== name) { await save({ name: next || DEFAULT_AGENT_NAME }); message.success(t('已重命名')); }
  }
  return <div className="pa-identity">
    <Popover trigger="click" placement="bottomLeft" arrow={false} open={picking} onOpenChange={setPicking} content={<div className="pa-avatars">
      <div role="radiogroup" aria-label={t('选择头像')}>{AVATAR_PRESETS.map(item => <Button key={item.id} type="text" shape="circle" role="radio" aria-checked={current === item.id} aria-label={item.id}
        className={current === item.id ? 'is-on' : ''} icon={<item.Icon size={20} />} onClick={() => { setPicking(false); void save({ avatar: 'preset:' + item.id }); }} />)}</div>
      <Button type="text" icon={<Image />} onClick={() => input.current?.click()}>{problem ? t('重新选择') : t('上传图片')}</Button>
      {problem && <span className="pa-error" role="alert">{problem}</span>}
      <input ref={input} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={event => void upload(event.target.files?.[0])} />
    </div>}>
      <button type="button" className="pa-bare" aria-label={t('更换头像')}><PersonalAvatar avatar={agent.config.avatar} name={name} size={40} /></button>
    </Popover>
    {draft === undefined ? <><h1>{name}</h1><IconButton label={t('重命名')} icon={<Pencil />} onClick={() => setDraft(name)} /></>
      : <Input autoFocus aria-label={t('智能体名称')} value={draft} maxLength={MAX_NAME_LENGTH} showCount placeholder={DEFAULT_AGENT_NAME}
        onChange={event => setDraft(event.target.value)} onBlur={() => void rename()} onPressEnter={() => void rename()} onKeyDown={event => { if (event.key === 'Escape') setDraft(undefined); }} />}
  </div>;
}

function PersonalAvatar({ avatar, name, size = 40 }: { avatar?: string; name: string; size?: number }) {
  const preset = presetOf(avatar);
  if (!preset) return <img className="pa-avatar" src={avatar} alt={name} width={size} height={size} />;
  return <span className="pa-avatar" role="img" aria-label={name} style={{ width: size, height: size }}><preset.Icon size={Math.round(size * 0.55)} /></span>;
}

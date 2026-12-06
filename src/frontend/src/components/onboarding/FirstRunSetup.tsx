import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Checkbox, Spin, Switch, message } from 'antd';
import { Check } from 'lucide-react';
import {
  completeFirstRunSetup, getMemorySettings, getModelProviderSchemas, getMyServiceConfigs, getOntologySettings, getUserPreferences,
  listModelProviders, listModelRoles, updateEvolutionPrefs, updateMemorySettings, updateMemoryWriteSettings, updateOntologySettings,
  updateUserPreferences, type AuthUser,
} from '../../api';
import { usePageConfig } from '../../hooks/usePageConfig';
import { getLang, setLang, t, type Lang } from '../../i18n';
import { useModelCapabilitiesStore, useSettingsStore } from '../../stores';
import { usePageConfigStore } from '../../stores/pageConfigStore';
import { resolveLoginLogoUrl } from '../../utils/pageConfigDefaults';
import { LogoutButton } from '../settings/LogoutButton';
import { Blank } from '../ui';
import { ModelStep } from './ModelStep';
import { ServiceStep } from './ServiceStep';
import { searchSummary, parserSummary } from './serviceSummary';

const STEP_KEY = 'hugagent_ce_setup_step_';
const LANGUAGES: Array<{ value: Lang; label: string }> = [{ value: 'zh-CN', label: '简体中文' }, { value: 'en', label: 'English' }];
const Step = { Language: 0, Model: 1, Search: 2, Parser: 3, Memory: 4, Done: 5 } as const;

function storedStep(userId: string): number {
  try {
    const value = Number(window.localStorage.getItem(STEP_KEY + userId));
    return Number.isInteger(value) && value >= Step.Language && value <= Step.Done ? value : Step.Language;
  } catch {
    return Step.Language;
  }
}

async function loadSetup() {
  const [models, roles, schemas, services, memory, rules] = await Promise.all([
    listModelProviders(), listModelRoles(), getModelProviderSchemas(), getMyServiceConfigs(), getMemorySettings(), getOntologySettings()]);
  return { models, roles, schemas, services, memory, rules };
}
type Setup = Awaited<ReturnType<typeof loadSetup>>;

/** 首次引导：一张清单，展开当前要做的一项。连上模型就能开始使用，其余以后在设置里补。 */
export function FirstRunSetup({ user, onComplete }: { user: AuthUser; onComplete: () => void }) {
  const brandName = usePageConfig('branding.product_name', 'HugAgentOS');
  const logo = usePageConfigStore(s => resolveLoginLogoUrl(s.config.branding));
  const [step, setStep] = useState<number>(() => storedStep(user.user_id));
  const [setup, setSetup] = useState<Setup>();
  const [loadError, setLoadError] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  // 学习新做法默认选上，条件不满足时不会生效
  const [choices, setChoices] = useState({ memory: false, write: false, learn: true, rules: false });

  const load = useCallback(async () => {
    setLoadError('');
    try {
      const next = await loadSetup();
      setSetup(next);
      setChoices(previous => ({ ...previous, memory: next.memory.memory_enabled, write: next.memory.memory_write_enabled, rules: next.rules.ontology_enabled }));
    } catch (error) {
      setLoadError((error as Error).message || t('服务无响应'));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const goTo = (next: number) => {
    setProblem('');
    setStep(next);
    try { window.localStorage.setItem(STEP_KEY + user.user_id, String(next)); } catch { /* 不能存时只是刷新后从头开始 */ }
  };
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setProblem('');
    try {
      await action();
    } catch (error) {
      setProblem((error as Error).message || t('保存失败，请重试'));
    } finally {
      setBusy(false);
    }
  };

  if (!setup) {
    return <main className="jx-authPage">{loadError
      ? <Blank error inline title={t('读取配置失败：{msg}', { msg: loadError })} onRetry={() => void load()} />
      : <div className="jx-setInline" role="status"><Spin size="small" />{t('正在读取配置')}</div>}</main>;
  }

  const modelFor = (role: string) => setup.models.find(model => model.is_active && model.provider_id === setup.roles.find(item => item.role_key === role)?.provider_id);
  const mainModel = modelFor('main_agent');
  const searchGroup = setup.services.find(group => group.group_key === 'internet_search');
  const parserGroup = setup.services.find(group => group.group_key === 'file_parser');

  // 没有记忆权限时，记忆和依赖它的学习都不显示、也不写入
  const memoryAllowed = user.can_use_memory !== false;
  const learnAllowed = memoryAllowed && user.can_use_evolution !== false;
  const memoryReady = setup.memory.mem0_available && setup.memory.embedding_available;
  const memoryOn = memoryReady && choices.memory;
  const learnReady = memoryOn && choices.write;

  const pickLanguage = (language: Lang) => run(async () => {
    const preferences = await getUserPreferences(user.user_id);
    await updateUserPreferences(user.user_id, { ...preferences, language });
    goTo(Step.Model);
    // 换语言会刷新页面，刷新后从「模型」继续
    if (language !== getLang()) setLang(language);
  });
  const saveChoices = async () => {
    await Promise.all([
      ...(memoryAllowed ? [updateMemorySettings(memoryOn), updateMemoryWriteSettings(memoryOn && choices.write)] : []),
      ...(learnAllowed ? [updateEvolutionPrefs({ enabled: learnReady && choices.learn })] : []),
      ...(setup.rules.allowed ? [updateOntologySettings(setup.rules.available && choices.rules)] : []),
    ]);
  };
  const finish = () => run(async () => {
    // 没走到最后一项就开始使用，也按界面上的选择保存，不留给后端默认值
    await saveChoices();
    await completeFirstRunSetup();
    try { window.localStorage.removeItem(STEP_KEY + user.user_id); } catch { /* 完成状态以后端为准 */ }
    await Promise.all([useSettingsStore.getState().loadMemorySettings(), useSettingsStore.getState().loadOntologySettings(), useModelCapabilitiesStore.getState().fetchCapabilities()]);
    message.success(t('欢迎使用 {name}', { name: brandName }));
    onComplete();
  });
  const set = (change: Partial<typeof choices>) => setChoices(previous => ({ ...previous, ...change }));

  const memoryStep = <div className="jx-setupForm jx-setupChoices">
    {memoryAllowed && <>
      <label><Switch size="small" checked={memoryOn} disabled={!memoryReady} onChange={memory => set({ memory })} />{t('长期记忆')}
        {!memoryReady && <span>{setup.memory.mem0_available ? t('需先配置索引模型') : t('记忆服务未配置')}</span>}</label>
      {memoryOn && <div><Checkbox checked={choices.write} onChange={event => set({ write: event.target.checked })}>{t('自动从对话中提取记忆')}</Checkbox></div>}
    </>}
    {learnAllowed && <label><Switch size="small" checked={learnReady && choices.learn} disabled={!learnReady} onChange={learn => set({ learn })} />{t('从对话中学习')}
      {memoryOn && !choices.write && <span>{t('需先开启自动提取记忆')}</span>}</label>}
    {setup.rules.allowed && <label><Switch size="small" checked={setup.rules.available && choices.rules} disabled={!setup.rules.available} onChange={rules => set({ rules })} />{t('按业务规则检查')}
      {!setup.rules.available && <span>{t('暂无业务规则')}</span>}</label>}
    <div className="jx-setInline"><Button type="primary" loading={busy} onClick={() => void run(async () => { await saveChoices(); goTo(Step.Done); })}>{t('继续')}</Button></div>
  </div>;
  const service = (group: typeof searchGroup, next: number) => group
    ? <ServiceStep group={group} onSkip={() => goTo(next)} onDone={async () => { await load(); goTo(next); }} />
    : <Button type="text" onClick={() => goTo(next)}>{t('跳过')}</Button>;

  const items: Array<{ label: string; summary: string; body: ReactNode }> = [
    { label: t('语言'), summary: LANGUAGES.find(item => item.value === getLang())?.label ?? '', body: <div className="jx-setupLanguages">
      {LANGUAGES.map(item => <Button key={item.value} className={item.value === getLang() ? 'is-on' : ''} aria-pressed={item.value === getLang()} disabled={busy}
        onClick={() => void pickLanguage(item.value)}>{item.label}</Button>)}</div> },
    { label: t('模型'), summary: [mainModel, modelFor('embedding'), modelFor('reranker')].filter(model => model).map(model => model?.display_name).join(t('，')),
      body: <ModelStep models={setup.models} roles={setup.roles} schemas={setup.schemas} onSaved={async () => { await load(); goTo(Step.Search); }} /> },
    { label: t('联网搜索'), summary: searchSummary(searchGroup), body: service(searchGroup, Step.Parser) },
    { label: t('文件解析'), summary: parserSummary(parserGroup), body: service(parserGroup, Step.Memory) },
    { label: setup.rules.allowed ? t('记忆和检查') : t('记忆'), summary: memoryOn ? t('记忆已开启') : t('记忆已关闭'), body: memoryStep },
  ];
  // 模型没连上时，后面的步骤都不能用
  const current = !mainModel && step > Step.Model ? Step.Model : step;
  return <main className="jx-setup">
    <header><img src={logo} alt={brandName} /><LogoutButton type="text" /></header>
    <section>
      <h1>{!mainModel ? t('配置模型以开始使用') : current === Step.Done ? t('配置完成') : t('模型已连接')}</h1>
      <ol>{items.map((item, index) => {
        const passed = index < current, done = passed && !!item.summary;
        const mark = done ? <Check aria-label={t('完成')} /> : <i />;
        if (index === current) return <li key={item.label} className="is-open" aria-current="step"><h2>{mark}{item.label}</h2><div>{item.body}</div></li>;
        return <li key={item.label}><Button type="text" disabled={!passed || busy} onClick={() => goTo(index)}>{mark}<span>{item.label}</span>
          <small>{passed ? item.summary || t('已跳过') : index === Step.Model ? t('必填') : ''}</small></Button></li>;
      })}</ol>
      {problem && <span className="jx-setError" role="alert">{problem}</span>}
      <div className="jx-setInline">
        <Button type={current === Step.Done ? 'primary' : 'default'} disabled={!mainModel} loading={busy && current === Step.Done} onClick={() => void finish()}>{t('开始使用')}</Button>
        {!mainModel && current === Step.Model && <span className="jx-setNote">{t('其余配置可稍后在设置中完成')}</span>}
      </div>
    </section>
  </main>;
}

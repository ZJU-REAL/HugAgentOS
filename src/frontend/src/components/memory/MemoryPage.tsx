import { useEffect, useMemo, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { Button, Segmented } from 'antd';
import { ChevronRight } from 'lucide-react';
import { useAuthStore, useSettingsStore } from '../../stores';
import { t } from '../../i18n';
import { SkeletonLines } from '../common/LoadState';
import { Blank, Page, SearchAction } from '../ui';
import { FactsList } from './FactsList';
import { LearningSettings } from './LearningSettings';
import { MemoryGraphView } from './MemoryGraphView';
import { MemoryMenu } from './MemoryMenu';
import { ProfileView } from './ProfileView';
import { Suggestions } from './Suggestions';
import { profileEntries } from './memoryProfileModel';
import './memory.css';

/** 右侧「关于你」只放前几项，其余展开看。 */
const SUMMARY = 5;

/** 记忆管理。记忆和从对话里学习是两项独立的权限，只开了学习的账号直接看到学习设置。 */
export function MemoryPage() {
  const memory = useAuthStore(state => state.authUser?.can_use_memory !== false);
  const learning = useAuthStore(state => state.authUser?.can_use_evolution !== false);
  if (memory) return <Memories learning={learning} />;
  return learning ? <Page title={t('学习设置')}><Suggestions /><LearningSettings /></Page> : null;
}

/** 记下的做法、关于你的档案和图谱。 */
function Memories({ learning }: { learning: boolean }) {
  const { memoryItems, memoryLoading, memoryProfile, memoryGraph, memoryGraphEnabled, memoryEnabled, memoryServiceAvailable,
    loadMemoryAllLayers, loadMemorySettings, loadMemories, loadMemoryProfile, loadMemoryGraph, removeMemory, toggleMemory } = useSettingsStore(useShallow(s => ({
    memoryItems: s.memoryItems, memoryLoading: s.memoryLoading, memoryProfile: s.memoryProfile,
    memoryGraph: s.memoryGraph, memoryGraphEnabled: s.memoryGraphEnabled, memoryEnabled: s.memoryEnabled,
    memoryServiceAvailable: s.memoryServiceAvailable, loadMemoryAllLayers: s.loadMemoryAllLayers,
    loadMemorySettings: s.loadMemorySettings, loadMemories: s.loadMemories, loadMemoryProfile: s.loadMemoryProfile,
    loadMemoryGraph: s.loadMemoryGraph, removeMemory: s.removeMemory, toggleMemory: s.toggleMemory
  })));
  const [view, setView] = useState<'list' | 'graph' | 'profile' | 'learning'>('list');
  const [query, setQuery] = useState('');
  useEffect(() => { void loadMemorySettings(); void loadMemoryAllLayers(); }, [loadMemorySettings, loadMemoryAllLayers]);
  // The graph is only read once its view is opened.
  const graphOpen = view === 'graph';
  useEffect(() => { if (graphOpen) void loadMemoryGraph(); }, [graphOpen, loadMemoryGraph]);
  const entries = useMemo(() => profileEntries(memoryProfile?.content_md || ''), [memoryProfile?.content_md]);
  const text = query.trim().toLowerCase();
  const found = useMemo(() => !text ? memoryItems
    : memoryItems.filter(item => [item.memory, item.why, item.applies_to, ...(item.tags || [])].some(value => value?.toLowerCase().includes(text))), [memoryItems, text]);

  if (view === 'profile') return <Page width="set" title={t('关于你')} onBack={() => setView('list')}
    actions={memoryProfile && <span className="jx-memCount">{t('{used} / {max} 字', { used: memoryProfile.length.toLocaleString(), max: memoryProfile.max_chars.toLocaleString() })}</span>}>
    <ProfileView entries={entries} onChange={loadMemoryProfile} />
  </Page>;

  if (view === 'learning') return <Page title={t('学习设置')} onBack={() => setView('list')}><LearningSettings /></Page>;

  const tools = <>
    <Segmented aria-label={t('显示方式')} value={view} onChange={value => setView(value as 'list' | 'graph')} options={[{ value: 'list', label: t('列表') }, { value: 'graph', label: t('图谱') }]} />
    <MemoryMenu onLearning={learning ? () => setView('learning') : undefined} />
  </>;
  if (view === 'graph') return <MemoryGraphView relations={memoryGraph} enabled={memoryGraphEnabled} onReload={loadMemoryGraph} tools={tools} />;

  return <Page title={t('记忆管理')} actions={<><SearchAction value={query} onChange={setQuery} placeholder={t('搜索记忆')} />{tools}</>}>
    {memoryLoading && !memoryItems.length ? <SkeletonLines rows={6} />
      : !memoryServiceAvailable && !memoryItems.length && !entries.length ? <>{learning && <Suggestions />}<Blank title={t('记忆服务未启用，请联系管理员')} /></>
      : <div className="jx-memColumns">
        <div>
          {learning && <Suggestions />}
          {!memoryEnabled && memoryServiceAvailable && <div className="jx-memNote">{t('长期保留未开启')}<Button size="small" onClick={() => void toggleMemory(true)}>{t('长期保留')}</Button></div>}
          {text && !found.length ? <Blank title={t('未找到“{query}”', { query })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} />
            : <FactsList query={text} items={found} onRemove={removeMemory} onEdited={() => void loadMemories()} />}
        </div>
        {entries.length > 0 && <aside className="jx-memAbout" aria-label={t('关于你')}>
          <header><h2>{t('关于你')}</h2><Button type="text" size="small" aria-label={t('展开关于你')} onClick={() => setView('profile')}><span>{t('展开')}</span><ChevronRight /></Button></header>
          <dl>{entries.slice(0, SUMMARY).map((entry, index) => <div key={entry.key || index}>{entry.key && <dt>{entry.key}</dt>}<dd>{entry.text}</dd></div>)}</dl>
        </aside>}
      </div>}
  </Page>;
}

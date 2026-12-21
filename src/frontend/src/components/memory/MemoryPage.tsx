import { useEffect, useMemo, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { Button, Segmented, Switch, Tooltip, message } from 'antd';
import { ChevronRight, GraduationCap, Trash2, Pencil, Brain } from 'lucide-react';
import { useAuthStore, useSettingsStore } from '../../stores';
import { t } from '../../i18n';
import { SkeletonLines } from '../common/LoadState';
import { Blank, Page, SearchAction, MoreMenu, confirmDanger, IconButton } from '../ui';
import { FactsList } from './FactsList';
import { LearningSettings } from './LearningSettings';
import { MemoryGraphView } from './MemoryGraphView';
import { useMemoryNoticeStore, useShowMemoryNotice } from '../../stores/memoryNoticeStore';
import { deleteProfileField, updateProfileField } from '../../api';
import { InlineEdit } from './InlineEdit';
import { useUndoableRemove } from './useUndoableRemove';
import { type ProfileEntry, profileEntries } from './memoryProfileModel';
import { Suggestions } from './Suggestions';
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

function MemoryMenu({ onLearning }: { onLearning?: () => void }) {
  const { memoryEnabled, memoryWriteEnabled, memoryServiceAvailable, embeddingAvailable, memoryItems, toggleMemory, toggleMemoryWrite, clearMemories } = useSettingsStore();
  const notice = useShowMemoryNotice();
  const setNotice = useMemoryNoticeStore(s => s.setUserPref);
  const option = (key: string, name: string, checked: boolean, disabled: boolean, reason: string, change: (value: boolean) => void) => ({
    key, label: <Tooltip title={disabled ? reason : undefined} placement="left"><label className="jx-memOption" onClick={event => event.stopPropagation()}>
      <span>{name}</span><Switch size="small" aria-label={name} checked={checked} disabled={disabled} onChange={change} /></label></Tooltip>,
  });
  const service = t('记忆服务未启用，请联系管理员');
  return <MoreMenu items={[
    option('write', t('自动记下新的'), memoryWriteEnabled, !memoryServiceAvailable, service, value => void toggleMemoryWrite(value)),
    // 已经打开的随时可以关掉；缺向量模型时只是不能再打开。
    option('keep', t('长期保留'), memoryEnabled, !memoryServiceAvailable || (!embeddingAvailable && !memoryEnabled),
      memoryServiceAvailable ? t('缺少向量模型，请联系管理员') : service, value => void toggleMemory(value)),
    option('notice', t('在对话中显示新增记忆'), notice, false, '', setNotice),
    ...(onLearning || memoryItems.length ? [{ type: 'divider' as const }] : []),
    ...(onLearning ? [{ key: 'learning', icon: <GraduationCap />, label: t('学习设置'), onClick: onLearning }] : []),
    ...(memoryItems.length ? [{ key: 'clear', icon: <Trash2 />, label: t('清空 {n} 条记忆', { n: memoryItems.length }),
      onClick: () => confirmDanger({ title: t('清空 {n} 条记忆？', { n: memoryItems.length }), content: t('此操作无法恢复。'), okText: t('清空'), onOk: clearMemories }) }] : []),
  ]} />;
}

function ProfileView({ entries, onChange }: { entries: ProfileEntry[]; onChange: () => Promise<void> }) {
  const [editing, setEditing] = useState<string>();
  const run = async (action: () => Promise<void>) => {
    try { await action(); await onChange(); }
    catch (exc) { message.error(exc instanceof Error ? exc.message : t('保存失败，请重试')); throw exc; }
  };
  const { hidden, ask } = useUndoableRemove(key => run(() => deleteProfileField(key)));
  if (!entries.length) return <Blank icon={<Brain />} title={t('暂无记忆')} />;
  return <dl className="jx-memProfile">{entries.map((entry, index) => {
    const key = entry.key;
    if (!key) return <div className="jx-memField" key={index}><dt /><dd>{entry.text}</dd></div>;
    if (hidden.has(key)) return null;
    return <div className="jx-memField jx-revealHost" key={key}><dt>{key}</dt>
      {editing === key ? <dd><InlineEdit label={key} value={entry.text} onClose={() => setEditing(undefined)} onSave={text => run(() => updateProfileField(key, text))} /></dd>
        : <><dd>{entry.text}</dd>
          <span className="jx-memRowActions jx-revealSwap">{/* layout-ok: two icon buttons inside one row */}
            <IconButton label={t('编辑')} icon={<Pencil />} onClick={() => setEditing(key)} />
            <IconButton label={t('删除')} icon={<Trash2 />} onClick={() => ask(key)} />
          </span></>}
    </div>;
  })}</dl>;
}

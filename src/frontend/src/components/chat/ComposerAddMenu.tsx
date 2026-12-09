import { useState, type ReactNode } from 'react';
import { Dropdown } from 'antd';
import {
  ArrowLeft, Bot, FolderOpen, Layers, ListChecks, Paperclip, Plug, Plus, Puzzle, Repeat, ScrollText, Zap,
} from 'lucide-react';
import { MySpaceImportModal } from '../file';
import { PluginAvatar } from '../catalog/PluginIconPicker';
import { McpIcon } from '../catalog/McpIcon';
import { SkillAvatar } from '../catalog/skillIcons';
import { AgentIcon } from '../agent/AgentIcon';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { usePageConfigStore } from '../../stores/pageConfigStore';
import { useCatalogStore } from '../../stores/catalogStore';
import { t } from '../../i18n';
import { Menu, MenuDivider, MenuItem, MenuSearch } from './menu';
import type { InputAreaProps, ComposerOptions } from './composerTypes';
import type { ComposerState } from './useComposerState';
import type { ComposerEditor } from './useComposerEditor';

interface Entry { key: string; name: string; kind: string; icon?: ReactNode; pick: () => void }
interface Category { key: string; label: string; icon: ReactNode; entries: Entry[]; emptyAction?: { label: string; run: () => void } }

/** 输入框左下的 +：文件、能力、处理方式都从这里加，也可以直接搜。 */
export function ComposerAddMenu({ state, editor, options, fileInputRef }: {
  state: ComposerState; editor: ComposerEditor; options: ComposerOptions;
  fileInputRef: InputAreaProps['fileInputRef'];
}) {
  const { attachOpen, setAttachOpen, isCE, isAppAllowed, compact, planMode, workflowModeOn, loopMode } = state;
  const isMobile = useIsMobileViewport();
  const prompts = usePageConfigStore((s) => s.promptHub);
  const [query, setQuery] = useState('');
  const [subQuery, setSubQuery] = useState('');
  const [category, setCategory] = useState<string | null>(null);

  const close = () => setAttachOpen(false);
  const run = (action: () => void) => () => { close(); action(); };

  const categories: Category[] = [
    ...(!options.disableMention ? [{
      key: 'agents', label: t('智能体'), icon: <Bot />,
      // 只列已启用的：未启用的选了也用不了
      entries: state.agents.filter((a) => a.is_enabled).map((a) => ({ key: a.agent_id, name: a.name, kind: t('智能体'), icon: <AgentIcon agent={a} size={16} />, pick: () => editor.onPickAgentFromMenu(a) })),
    }] : []),
    {
      key: 'skills', label: t('技能'), icon: <Zap />,
      entries: state.skills.filter((s) => s.enabled).map((s) => ({ key: s.id, name: s.name, kind: t('技能'), icon: <SkillAvatar icon={s.icon} name={s.name} size={16} />, pick: () => editor.onPickSkillFromMenu(s.id, s.name) })),
    },
    {
      key: 'connectors', label: t('连接器'), icon: <Plug />,
      entries: state.connectors.filter((c) => c.enabled).map((c) => ({ key: c.id, name: c.name, kind: t('连接器'), icon: <McpIcon id={c.id} icon={c.icon} size={16} />, pick: () => editor.onPickConnectorFromMenu(c.id, c.name) })),
    },
    {
      key: 'plugins', label: t('插件'), icon: <Puzzle />, emptyAction: { label: t('前往插件市场'), run: () => useCatalogStore.getState().setPanel('ability_center', 'plugins') },
      entries: state.installedPlugins.filter((p) => p.callable !== false && p.enabled !== false).map((p) => ({
        key: p.install_id, name: p.name, kind: t('插件'), icon: <PluginAvatar icon={p.icon} size={16} />, pick: () => editor.onPickPluginFromMenu(p),
      })),
    },
    // 提示词：社区版没有；商业版按「应用可见范围」放行。
    ...(!compact && !isCE && isAppAllowed('prompt_hub') ? [{
      key: 'prompts', label: t('提示词'), icon: <ScrollText />,
      entries: prompts.map((p, index) => ({ key: String(index), name: p.title, kind: t('提示词'), pick: () => state.setInput(p.content) })),
    }] : []),
  ];

  const find = (entries: Entry[], text: string) => {
    const needle = text.trim().toLowerCase();
    return needle ? entries.filter((entry) => entry.name.toLowerCase().includes(needle)) : entries;
  };
  const rows = (entries: Entry[], showKind: boolean) => entries.map((entry) => (
    <MenuItem key={`${entry.kind}-${entry.key}`} label={entry.name} icon={entry.icon} title={entry.name}
      extra={showKind ? entry.kind : undefined} onClick={run(entry.pick)} />
  ));

  const sub = categories.find((item) => item.key === category);
  const openCategory = (key: string) => { if (key !== category) { setCategory(key); setSubQuery(''); } };
  const subMenu = sub && <Menu key={sub.key} label={sub.label} className="jx-addMenu-sub">
    {isMobile && <><MenuItem label={sub.label} icon={<ArrowLeft />} onClick={() => setCategory(null)} /><MenuDivider /></>}
    {sub.entries.length > 0 && <MenuSearch value={subQuery} onChange={setSubQuery} />}
    <div className="jx-menuScroll">{rows(find(sub.entries, subQuery), false)}</div>
    {find(sub.entries, subQuery).length === 0 && (sub.emptyAction && sub.entries.length === 0
      ? <MenuItem label={sub.emptyAction.label} icon={sub.icon} onClick={run(sub.emptyAction.run)} />
      : <div className="jx-menuEmpty">{sub.entries.length ? t('无匹配结果') : t('暂无{name}', { name: sub.label })}</div>)}
  </Menu>;

  const found = query.trim() ? find(categories.flatMap((item) => item.entries), query) : null;
  const leave = () => { if (!isMobile) setCategory(null); };
  const root = <Menu label={t('添加')} className="jx-addMenu-root">
    <MenuSearch value={query} onChange={(value) => { setQuery(value); setCategory(null); }} autoFocus={!isMobile}
      placeholder={t('搜索技能、智能体、连接器')} />
    {found ? <div className="jx-menuScroll">
      {rows(found, true)}
      {found.length === 0 && <div className="jx-menuEmpty">{t('无匹配结果')}</div>}
    </div> : <>
      <MenuItem label={state.canReadImage ? t('文件和图片') : t('文件和图片（当前模型不支持识图）')} icon={<Paperclip />}
        onHover={leave} onClick={() => { close(); fileInputRef.current?.click(); }} />
      {!state.activeLocalMode && <MenuItem label={t('我的空间')} icon={<FolderOpen />} onHover={leave}
        onClick={run(() => state.setMySpaceImportOpen(true))} />}
      <MenuDivider />
      {categories.map((item) => <MenuItem key={item.key} label={item.label} icon={item.icon} more
        open={item.key === category} onHover={() => { if (!isMobile) openCategory(item.key); }} onClick={() => openCategory(item.key)} />)}
      {!compact && <>
        <MenuDivider />
        {isAppAllowed('plan_mode') && <MenuItem label={t('计划模式')} icon={<ListChecks />} checked={planMode} onHover={leave}
          onClick={run(() => planMode ? state.onCloseMode('plan') : state.onEnterMode('plan'))} />}
        <MenuItem label={t('工作流模式')} icon={<Layers />} checked={workflowModeOn} onHover={leave}
          onClick={run(() => workflowModeOn ? state.onCloseMode('workflow') : state.onEnterMode('workflow'))} />
        {state.showLoopEntry && <MenuItem label={t('自主循环')} icon={<Repeat />} checked={loopMode} onHover={leave}
          onClick={run(() => state.setLoopMode(!loopMode))} />}
      </>}
    </>}
  </Menu>;

  return <>
    <Dropdown trigger={['click']} placement="topLeft" destroyOnHidden open={attachOpen}
      onOpenChange={(open) => {
        setAttachOpen(open);
        setQuery(''); setSubQuery(''); setCategory(null);
        if (!open) return;
        if (!options.disableMention && state.agents.length === 0) void state.fetchAgents();
        const config = usePageConfigStore.getState();
        if (!config.loaded && !config.fetching) void config.fetchConfig();
      }}
      popupRender={() => <div className="jx-addMenu">{!(isMobile && sub) && root}{subMenu}</div>}>
      <button type="button" className={`jx-composerIcon jx-attachBtn${attachOpen ? ' open' : ''}`} title={t('添加')} aria-label={t('添加文件')}>
        <Plus />
      </button>
    </Dropdown>
    <MySpaceImportModal draftKey={state.draftKey} open={state.mySpaceImportOpen} onClose={() => state.setMySpaceImportOpen(false)} />
  </>;
}

import { useCallback, useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { Button, message } from 'antd';
import { ListChecks, RotateCw } from 'lucide-react';
import { Blank, MoreMenu } from '../../ui';
import { SkeletonLines } from '../../common/LoadState';
import { personalApi, errorText, type MemoryLint, type MemoryPages } from '../api';
import { t } from '../../../i18n';
import { MemoryWiki } from './MemoryWiki';
import { MemoryChanges, type ChangeFilter } from './MemoryChanges';
import { PersonalDreaming } from './PersonalDreaming';
import './memory-panel.css';

type MemoryTab = 'pages' | 'changes' | 'dreaming';

interface PersonalMemoryProps {
  /** The platform journal's write status from the monitor. */
  status?: { available: boolean; pending: number; retrying: number };
  /** Where the top bar takes this view's own tabs. */
  tools: HTMLElement | null;
  name: string;
  onTalk: () => void;
}

/** The owner's view of the agent's memory: its pages, every change to them, and the nightly tidying. */
export function PersonalMemory({ status, tools, name, onTalk }: PersonalMemoryProps) {
  const [tab, setTab] = useState<MemoryTab>('pages');
  const [data, setData] = useState<MemoryPages>();
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [filter, setFilter] = useState<ChangeFilter>({});
  const [lint, setLint] = useState<MemoryLint>();
  const [dirty, setDirty] = useState(false);
  // Where the owner wants to go while a page has unsaved edits; the page asks before letting go.
  const [leaving, setLeaving] = useState<() => void>();
  const reload = useCallback(() => setRevision(value => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    personalApi.memoryPages(controller.signal).then(next => { setData(next); setError(''); })
      .catch((exc: unknown) => { if (!controller.signal.aborted) setError(errorText(exc)); });
    return () => controller.abort();
  }, [revision]);

  const guard = useCallback((action: () => void) => { if (dirty) setLeaving(() => action); else action(); }, [dirty]);
  const leave = useCallback((go: boolean) => { const action = leaving; setLeaving(undefined); if (go) { setDirty(false); action?.(); } }, [leaving]);
  const open = (path: string | null) => guard(() => { setSelected(path); setTab('pages'); });
  const changesOf = (next: ChangeFilter) => guard(() => { setFilter(next); setTab('changes'); });
  async function check() {
    try { const result = await personalApi.memoryLint(); if (result.findings?.length) { setLint(result); open(null); } else { setLint(undefined); message.success(t('没有发现问题')); } }
    catch (exc) { message.error(errorText(exc)); }
  }

  const tabs: [MemoryTab, string][] = [['pages', t('页面')], ['changes', t('修改记录')], ['dreaming', t('每晚整理')]];
  const bar = tools && createPortal(<>
    <span role="tablist" aria-label={t('记忆')} className="pa-tabs">{tabs.map(([key, label]) => <Button key={key} type="text" size="small" role="tab" aria-selected={key === tab} className={key === tab ? 'is-on' : ''} onClick={() => guard(() => setTab(key))}>{label}</Button>)}</span>
    {tab === 'pages' && <MoreMenu items={[{ key: 'check', icon: <ListChecks />, label: t('检查一遍'), onClick: () => void check() }, { key: 'refresh', icon: <RotateCw />, label: t('刷新'), onClick: reload }]} />}
  </>, tools);
  const pages = data?.pages || [];
  const body = error ? <Blank error title={error} action={<Button size="small" onClick={reload}>{t('重新加载')}</Button>} />
    : !data ? <SkeletonLines rows={8} />
    : !data.available ? <Blank title={t('工作区未配置，请联系管理员')} />
    : tab === 'changes' ? <MemoryChanges key={revision} filter={filter} onFilter={setFilter} pages={pages} agentName={name} onOpen={open} />
    : tab === 'dreaming' ? <PersonalDreaming pages={pages} agentName={name} onChanged={reload} onOpen={open} />
    : !pages.length ? <Blank title={t('暂无记忆')} action={<Button size="small" onClick={onTalk}>{t('前往对话', { name })}</Button>} />
    : <MemoryWiki data={data} selected={selected} agentName={name} lint={lint} delayed={!!status && (!status.available || status.retrying > 0)}
      onOpen={open} onChanges={changesOf} onDirty={setDirty} leaving={!!leaving} onLeave={leave} onSaved={reload} />;
  return <>{bar}<div className="pa-mem">{body}</div></>;
}

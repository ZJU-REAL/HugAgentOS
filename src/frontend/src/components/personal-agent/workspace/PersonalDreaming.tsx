import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Select, Tooltip, message } from 'antd';
import { LoaderCircle, RotateCw } from 'lucide-react';
import { SkeletonLines } from '../../common/LoadState';
import { AskCard, Blank, IconButton, Row, Split, confirmDanger } from '../../ui';
import { personalApi, errorText, type MemoryPage, type MemorySnapshot, type PersonalDreamingStatus } from '../api';
import { subscribePersonalChanges } from '../shared/liveFeed';
import { elapsed, when } from '../shared/when';
import { userMarkdownHtml } from '../../../utils/userMarkdown';
import { t } from '../../../i18n';
import { fileLabel } from './memoryLabels';
import { latestReport } from './memoryText';

const HOURS = Array.from({ length: 24 }, (_, hour) => ({ value: hour, label: String(hour).padStart(2, '0') + ':00' }));

interface PersonalDreamingProps { pages: MemoryPage[]; agentName: string; onChanged: () => void; onOpen: (path: string) => void }

/** The nightly tidying: when it runs, what the last one did, and the snapshots taken before each. */
export function PersonalDreaming({ pages, agentName, onChanged, onOpen }: PersonalDreamingProps) {
  const [status, setStatus] = useState<PersonalDreamingStatus | null>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<string | null>();
  const [showAll, setShowAll] = useState(false);
  const [snapshots, setSnapshots] = useState<MemorySnapshot[]>();
  const [snapshotError, setSnapshotError] = useState('');
  const [asking, setAsking] = useState(false);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try { const next = await personalApi.dreaming(signal); if (!signal?.aborted) { setStatus(next); setError(''); } }
    catch (exc) { if (!signal?.aborted) setError(errorText(exc)); }
  }, []);
  const loadReport = useCallback(async (signal?: AbortSignal) => {
    try { const file = await personalApi.workspaceFile('DREAMS.md', signal); if (!signal?.aborted) setReport(file.content ?? ''); }
    catch { if (!signal?.aborted) setReport(null); }
  }, []);
  const loadSnapshots = useCallback(async (signal?: AbortSignal) => {
    try { const data = await personalApi.memorySnapshots(signal); if (!signal?.aborted) { setSnapshots(data.items ?? []); setSnapshotError(''); } }
    catch (exc) { if (!signal?.aborted) setSnapshotError(errorText(exc)); }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal); void loadReport(controller.signal); void loadSnapshots(controller.signal);
    // A run's progress is written to the agent's own conversation and settings, and the server signals each write.
    const unsubscribe = subscribePersonalChanges(signal => { if (signal.type !== 'down') void refresh(controller.signal); });
    return () => { controller.abort(); unsubscribe(); };
  }, [refresh, loadReport, loadSnapshots]);

  // When a run this view watched finishes, its report and snapshot are new and pages changed.
  const runState = status?.status;
  const previous = useRef(runState);
  useEffect(() => {
    const was = previous.current;
    previous.current = runState;
    if ((was === 'running' || was === 'pending') && runState !== was) { void loadReport(); void loadSnapshots(); onChanged(); }
  }, [runState, loadReport, loadSnapshots, onChanged]);

  const update = async (patch: { hour?: number }) => {
    setBusy(true); setError('');
    try { await personalApi.settings({ dreaming: patch }); await refresh(); }
    catch (exc) { setError(errorText(exc)); }
    finally { setBusy(false); }
  };
  const run = async () => {
    setBusy(true); setError('');
    try { setStatus(await personalApi.runDreaming()); }
    catch (exc) { setError(errorText(exc)); }
    finally { setBusy(false); }
  };
  const restore = (snapshot: MemorySnapshot) => confirmDanger({
    title: t('恢复到{time}？', { time: when(snapshot.at, true) }), content: t('所有记忆将恢复到快照时的状态，之后新建的页面会被删除。每处修改均可单独撤销。'), okText: t('恢复'),
    onOk: async () => {
      try {
        const result = await personalApi.restoreMemorySnapshot(snapshot.id);
        message.success(result.changed.length ? t('已恢复 {n} 个文件', { n: result.changed.length }) : t('与快照一致，无改动'));
        onChanged();
      } catch (exc) { message.error(errorText(exc)); }
    },
  });

  const shown = useMemo(() => (report ? latestReport(report) : null), [report]);
  const active = runState === 'running' || runState === 'pending';
  const stuck = runState === 'retry' || runState === 'failed';
  // A page named in the report opens it; its identifier is replaced by what people call it.
  const html = useMemo(() => userMarkdownHtml((showAll ? report || '' : shown?.report || '').replace(/\[\[([a-z0-9-]+)\]\]/g, (_, slug: string) => '**' + fileLabel('/workspace/memory/' + slug + '.md', pages) + '**')), [report, shown, showAll, pages]);
  if (status === null) return <Blank title={t('{name} 尚未创建', { name: agentName })} />;

  const line = active ? <span><LoaderCircle className="pa-spin" />{runState === 'pending' ? t('等待整理') : status?.started_at ? t('正在整理，已用时 {time}', { time: elapsed(status.started_at) }) : t('正在整理')}</span>
    : stuck ? <span className="pa-error">{(status?.error || t('整理未完成')) + (runState === 'retry' && status?.next_retry ? t('，将于 {time} 重试', { time: when(status.next_retry, true) }) : t('，不再自动重试'))}</span>
    : error ? <span className="pa-error">{error}</span>
    : <span>{status?.completed_at ? t('上次整理：{last}，下次：{next}', { last: when(status.completed_at, true), next: when(status.next_run, true) }) : status && t('下次 {next}', { next: when(status.next_run, true) })}</span>;
  return <div className="pa-dreaming"><Split width={264} list={<nav className="pa-mem-nav" aria-label={t('快照')}>
    <Tooltip title={t('整理前自动保存')} placement="right"><small className="pa-mem-caption">{t('整理前的快照，留最近 14 份')}</small></Tooltip>
    {snapshotError ? <Blank error title={snapshotError} action={<Button size="small" onClick={() => void loadSnapshots()}>{t('重试')}</Button>} />
      : !snapshots ? <SkeletonLines rows={3} />
      : !snapshots.length ? <p className="pa-muted">{t('暂无快照')}</p>
      : snapshots.map(snapshot => <Row key={snapshot.id} title={<span title={snapshot.note || undefined}>{when(snapshot.at, true)}</span>} end={t('{n} 个文件', { n: snapshot.files })}
        actions={<Button size="small" disabled={active} onClick={() => restore(snapshot)}>{t('恢复')}</Button>} />)}
  </nav>}>
    <article className="pa-view">
      <div className="pa-scroll"><div className="pa-doc">
        {status === undefined ? (error ? <Blank error title={error} action={<Button size="small" onClick={() => void refresh()}>{t('重试')}</Button>} /> : <SkeletonLines rows={3} />) : <div className="pa-sentence">{t('每天')}
          <Select aria-label={t('每天整理时间')} value={status.hour} disabled={busy} options={HOURS} onChange={hour => void update({ hour })} />{t('整理一次')}</div>}
        {report === undefined ? <SkeletonLines rows={4} /> : !report?.trim() ? <Blank title={t('尚未整理')} action={<Button size="small" disabled={active} onClick={() => setAsking(true)}>{t('立即整理')}</Button>} />
          : <div className="jx-md pa-mem-report" dangerouslySetInnerHTML={{ __html: html }} onClick={event => {
            const name = (event.target as HTMLElement).closest('strong')?.textContent;
            const page = name && pages.find(item => fileLabel(item.path, pages) === name);
            if (page) onOpen(page.path);
          }} />}
      </div></div>
      {asking ? <AskCard className="pa-view-ask" title={t('立即整理记忆？')} actions={<><Button type="primary" loading={busy} onClick={() => void run().then(() => setAsking(false))}>{t('开始整理')}</Button><Button type="text" onClick={() => setAsking(false)}>{t('取消')}</Button></>}>
        {t('预计需要几分钟到十几分钟，期间无法修改记忆。整理前会自动保存快照。')}</AskCard>
        : <div className="pa-bar" role="status">{line}
          {shown?.more && <Button type="text" size="small" onClick={() => setShowAll(!showAll)}>{showAll ? t('仅看最近一次') : t('历史报告')}</Button>}
          <IconButton label={t('刷新')} icon={<RotateCw />} onClick={() => { void refresh(); void loadReport(); void loadSnapshots(); }} />
          {!active && <Button size="small" onClick={() => setAsking(true)}>{stuck ? t('立即重试') : t('立即整理')}</Button>}</div>}
    </article>
  </Split></div>;
}

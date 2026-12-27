import { useEffect, useRef, useState } from 'react';
import { CircleAlert, CircleStop, X } from 'lucide-react';
import { parseServerTime } from '../../utils/date';
import { IconButton } from '../ui';
import { ComposerStrip, Spinner } from './ComposerStrip';
import { listChatJobs, cancelJobApi, getJobApi, getChatDetail, toPlanProgress } from '../../api';
import { isLocalDraftChat, useChatStore } from '../../stores';
import { subscribeJobActivity } from '../../utils/jobActivity';
import { createJobPoller } from './jobPolling';
import { getOpeningChatJobs } from '../../hooks/openingChat';
import { reloadChatHistory } from '../../hooks/useChatInit';
import type { JobBrief } from '../../types';
import { t } from '../../i18n';

const POLL_MS = 5000;
const TAIL_POLL_MS = 15_000;
const POST_JOB_WATCH_MS = 10 * 60 * 1000;
const ENDED_LOOKBACK_MS = 6 * 60 * 60 * 1000;

function elapsedLabel(startedAt?: string | null): string {
  const ts = parseServerTime(startedAt);
  if (!Number.isFinite(ts)) return '';
  const min = Math.floor(Math.max(0, Date.now() - ts) / 60000);
  if (min < 1) return t('不到 1 分钟');
  if (min < 60) return t('{n} 分钟', { n: min });
  return t('{h} 小时 {m} 分', { h: Math.floor(min / 60), m: min % 60 });
}

const phaseLabel = (job: JobBrief) => (job.status === 'pending' ? t('启动中') : t('正在建立工作项台账'));
const endedLabel = (job: JobBrief) => (job.status === 'failed' ? t('作业失败')
  : job.status === 'interrupted' ? t('作业已失联，可续跑')
  : job.status === 'cancelled' ? t('作业已取消') : '');

export function JobProgressStrip({ chatId }: { chatId: string }) {
  const [jobs, setJobs] = useState<JobBrief[]>([]);
  const [ended, setEnded] = useState<JobBrief[]>([]);
  const [cancelling, setCancelling] = useState('');
  const chatRef = useRef(chatId);
  chatRef.current = chatId;
  const seenRef = useRef<Set<string>>(new Set());
  const sessionStampRef = useRef('');
  const isDraft = useChatStore((s) => !chatId || isLocalDraftChat(chatId) || !s.currentUserId);

  useEffect(() => {
    seenRef.current = new Set();
    sessionStampRef.current = '';
    setEnded([]);
    setJobs([]);
    if (!chatId || isDraft) return;
    let alive = true;
    const current = () => alive && chatRef.current === chatId;

    const catchUpWithServer = async () => {
      let detail: Awaited<ReturnType<typeof getChatDetail>>;
      try { detail = await getChatDetail(chatId); } catch { return; }
      if (!current()) return;
      const store = useChatStore.getState();
      const persisted = toPlanProgress((detail.metadata as Record<string, unknown> | undefined)?.plan_progress);
      if (persisted) {
        const livePlan = store.planProgress[chatId];
        if (!livePlan || livePlan.updatedAt < persisted.updatedAt) store.setPlanProgress(chatId, persisted);
      }
      const stamp = String(detail.updated_at || '');
      if (!stamp || !sessionStampRef.current) { if (stamp) sessionStampRef.current = stamp; return; }
      if (stamp === sessionStampRef.current) return;
      sessionStampRef.current = stamp;
      if (!store.sendingChatIds.has(chatId) && !store.activeRuns[chatId]) void reloadChatHistory(chatId);
    };

    const applyLive = async (rows: JobBrief[]) => {
      setJobs(rows);
      const liveIds = new Set(rows.map((r) => r.job_id));
      const vanished = [...seenRef.current].filter((id) => !liveIds.has(id));
      seenRef.current = liveIds;
      for (const id of vanished) {
        try {
          const final = await getJobApi(id);
          if (!current()) return;
          if (final.status !== 'completed') setEnded((prev) => (prev.some((j) => j.job_id === id) ? prev : [...prev, final]));
          const pp = useChatStore.getState().planProgress[chatRef.current];
          if (pp && pp.source === 'agent' && !pp.done) {
            useChatStore.getState().setPlanProgress(chatRef.current, { ...pp, done: true, updatedAt: Date.now() });
          }
        } catch { /* ignore */ }
      }
    };

    const poller = createJobPoller({
      intervalMs: POLL_MS,
      tailIntervalMs: TAIL_POLL_MS,
      watchMs: POST_JOB_WATCH_MS,
      listLive: async () => {
        const rows = await listChatJobs(chatId);
        if (!current()) return false;
        await applyLive(rows);
        return rows.length > 0;
      },
      catchUp: async () => { if (current()) await catchUpWithServer(); },
    });

    void (async () => {
      let all: JobBrief[];
      try { all = await getOpeningChatJobs(chatId); } catch { return; }
      if (!current()) return;
      const cutoff = Date.now() - ENDED_LOOKBACK_MS;
      const stale = all.filter((j) => {
        if (['completed', 'pending', 'running'].includes(j.status)) return false;
        const ts = parseServerTime(j.completed_at || j.created_at);
        return Number.isFinite(ts) && ts >= cutoff;
      });
      if (stale.length) setEnded((prev) => { const known = new Set(prev.map((j) => j.job_id)); return [...prev, ...stale.filter((j) => !known.has(j.job_id))]; });
      const live = all.filter((j) => j.status === 'pending' || j.status === 'running');
      if (!live.length) return;
      setJobs(live);
      seenRef.current = new Set(live.map((j) => j.job_id));
      poller.arm();
      void catchUpWithServer();
    })();

    const stopJobSignal = subscribeJobActivity((id) => { if (id === chatId) poller.wake(); });
    let busy = useChatStore.getState().sendingChatIds.has(chatId) || !!useChatStore.getState().activeRuns[chatId];
    const stopRunWatch = useChatStore.subscribe((s) => {
      const next = s.sendingChatIds.has(chatId) || !!s.activeRuns[chatId];
      if (busy && !next) poller.wake();
      busy = next;
    });
    const onVisibility = () => poller.visibilityChanged();
    document.addEventListener('visibilitychange', onVisibility);
    return () => { alive = false; poller.dispose(); stopJobSignal(); stopRunWatch(); document.removeEventListener('visibilitychange', onVisibility); };
  }, [chatId, isDraft]);

  const onCancel = async (jobId: string) => {
    setCancelling(jobId);
    try { await cancelJobApi(jobId); setJobs((prev) => prev.filter((j) => j.job_id !== jobId)); } catch { /* refreshed on next poll */ }
    finally { setCancelling(''); }
  };

  return <>
    {ended.map((job) => {
      const { total = 0, settled = 0 } = job.stats || {};
      return <ComposerStrip key={`ended-${job.job_id}`} icon={<CircleAlert />} title={job.name || t('批量作业')}
        error={<span title={job.error || undefined}>{[endedLabel(job), job.error].filter(Boolean).join('，')}</span>}
        detail={total > 0 ? `${settled}/${total}` : undefined}
        actions={<IconButton label={t('知道了')} icon={<X />} onClick={() => setEnded((prev) => prev.filter((j) => j.job_id !== job.job_id))} />} />;
    })}
    {jobs.map((job) => {
      const { total = 0, settled = 0, failed = 0 } = job.stats || {};
      const elapsed = elapsedLabel(job.started_at || job.created_at);
      return <ComposerStrip key={job.job_id} icon={<Spinner />} title={job.name || t('批量作业')}
        error={failed > 0 ? t('失败 {n}', { n: failed }) : undefined}
        detail={[total > 0 ? `${settled}/${total}` : phaseLabel(job), elapsed].filter(Boolean).join('，')}
        actions={<IconButton label={t('取消后台作业')} icon={<CircleStop />} disabled={cancelling === job.job_id} onClick={() => void onCancel(job.job_id)} />} />;
    })}
  </>;
}

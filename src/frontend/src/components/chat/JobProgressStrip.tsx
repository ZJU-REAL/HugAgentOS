import { parseServerTime } from '../../utils/date';
import { useEffect, useRef, useState } from 'react';
import { CircleAlert, CircleStop, X } from 'lucide-react';
import { IconButton } from '../ui';
import { ComposerStrip, Spinner } from './ComposerStrip';
import { listChatJobs, cancelJobApi, getJobApi, getChatDetail, toPlanProgress } from '../../api';
import { isLocalDraftChat, useChatStore } from '../../stores';
import { subscribeJobActivity } from '../../utils/jobActivity';
import { createJobPoller } from './jobPolling';
import { reloadChatHistory } from '../../hooks/useChatInit';
import type { JobBrief } from '../../types';
import { t } from '../../i18n';

/* ───────────────────────────────────────────
   Job bar — 工作流模式下钉在输入框上方的后台作业状态条。

   为什么必须有：作业跑在后台，主对话是安静的。没有这条，用户根本判断不出
   "工作流模式到底有没有在跑"——只能干等或反复追问，而每次追问都是一轮真实推理。
   这条走 REST 轮询（一次 SQL 聚合），和模型完全无关，所以看进度是零推理成本的。

   与 PlanStrip 的分工：那条是模型自己报的计划步骤，这条是后台作业的
   真实台账。两条可以同时出现，互不干扰。
   ─────────────────────────────────────────── */

/** 作业活着时轮询要跟得上肉眼；不活跃就彻底停表，别给后端凭空加常驻负载。 */
const POLL_MS = 5000;

/** 作业都结束了、还在等交付轮的那段时间：交付轮本身会被运行列表发现并实时跟随，
 *  这里只是兜底，看得慢一点。 */
const TAIL_POLL_MS = 15_000;

/** 作业进终态后还要盯多久 —— 交付轮（后端自己发起的那一轮）通常一两分钟内跑完，
 *  留足余量；到点停表，不给后端留常驻轮询。 */
const POST_JOB_WATCH_MS = 10 * 60 * 1000;

/** 重新挂载时往回捞多久的「没善终」作业。太长会把几天前的旧账翻出来，太短又盖不住
 *  「跑着跑着去开了个会」这种再正常不过的离开时长。 */
const ENDED_LOOKBACK_MS = 6 * 60 * 60 * 1000;

function elapsedLabel(startedAt?: string | null): string {
  const ts = parseServerTime(startedAt);
  if (!Number.isFinite(ts)) return '';
  // 时钟漂移（浏览器比服务端慢一点）会让刚提交的作业算出负数——按刚开始处理，别显示空白
  const ms = Math.max(0, Date.now() - ts);
  const min = Math.floor(ms / 60000);
  if (min < 1) return t('不到 1 分钟');
  if (min < 60) return t('{n} 分钟', { n: min });
  return t('{h} 小时 {m} 分', { h: Math.floor(min / 60), m: min % 60 });
}

/** 台账还没建起来时的阶段说明 —— 只给一个转圈的菊花，用户没法判断是在启动还是已经僵住。 */
function phaseLabel(job: JobBrief): string {
  if (job.status === 'pending') return t('启动中');
  return t('正在建立工作项台账');
}

/** 作业没能善终时的一句话说明（状态条会带着它多留一会儿再消失）。 */
function endedLabel(job: JobBrief): string {
  if (job.status === 'failed') return t('作业失败');
  if (job.status === 'interrupted') return t('作业已失联，可续跑');
  if (job.status === 'cancelled') return t('作业已取消');
  return '';
}

export function JobProgressStrip({ chatId }: { chatId: string }) {
  const [jobs, setJobs] = useState<JobBrief[]>([]);
  const [ended, setEnded] = useState<JobBrief[]>([]);
  const [cancelling, setCancelling] = useState<string>('');
  // 轮询在 effect 外也要能读到最新会话，避免切会话后旧定时器把旧数据写回来
  const chatRef = useRef(chatId);
  chatRef.current = chatId;
  // 见过的在跑作业。列表接口只给未结束的，作业一旦进终态就直接从列表里消失——
  // 没有这份记录，失败的作业就是「状态条忽然不见了」，用户永远不知道它是跑完了还是崩了。
  const seenRef = useRef<Set<string>>(new Set());
  // 会话追平用的游标：上次看到的 updated_at（服务端又写东西了的判据）。
  // 作业结束后还要盯多久由 createJobPoller 管。
  const sessionStampRef = useRef<string>('');

  // 浏览器里的新对话草稿（还没发过一句话）服务端没有它，也不可能有作业
  const isDraft = useChatStore((s) => !chatId || isLocalDraftChat(chatId) || !s.currentUserId);

  useEffect(() => {
    seenRef.current = new Set();
    sessionStampRef.current = '';
    setEnded([]);
    setJobs([]);
    if (!chatId || isDraft) return;
    let alive = true;
    const current = () => alive && chatRef.current === chatId;

    /** 把服务端这段时间自己产出的东西**拉回页面** —— 这是后台作业最容易掉链子的地方。
     *
     *  作业跑在后台，进度播报轮和最后的交付轮都是**后端自己发起**的：用户没点任何东西，
     *  页面上也没有任何本地流。跟随那条流靠的是"这个标签页恰好开着、可见、并且在轮询到
     *  它的那几秒里它还活着"——而后台作业的整个用途就是让用户走开去干别的。人一走开，
     *  交付轮跑完了页面也一无所知：既不显示交付那条消息（连带里面的产物卡片），计划栏
     *  也停在离开时那一步。这正是"跑完了但结果没进工作区、计划没到 5/5"的成因——库里
     *  两样都是对的，只是没人把它们取回来。
     *
     *  所以这里不依赖 SSE：作业活着、以及作业结束后的一段时间里，盯住会话的 updated_at
     *  （后端每落一条消息都会推进它）。一变就把历史重新拉一遍；计划栏则直接按服务端
     *  快照更新。本地正在跟流时让路，别和实时流抢着写同一段气泡。 */
    const catchUpWithServer = async () => {
      let detail: Awaited<ReturnType<typeof getChatDetail>>;
      try {
        detail = await getChatDetail(chatId);
      } catch {
        return; // 查不到就等下一轮，别把状态条搞抖
      }
      if (!current()) return;

      const store = useChatStore.getState();
      const persisted = toPlanProgress((detail.metadata as Record<string, unknown> | undefined)?.plan_progress);
      if (persisted) {
        const livePlan = store.planProgress[chatId];
        if (!livePlan || livePlan.updatedAt < persisted.updatedAt) {
          store.setPlanProgress(chatId, persisted);
        }
      }

      const stamp = String(detail.updated_at || '');
      if (!stamp) return;
      if (!sessionStampRef.current) {
        sessionStampRef.current = stamp; // 首次只记基准，不触发重载
        return;
      }
      if (stamp === sessionStampRef.current) return;
      sessionStampRef.current = stamp;
      // 本地已经在跟这条会话的流了（用户自己发的消息 / 已经挂上了交付轮）→ 让它去写，
      // 这里重载只会把正在流式渲染的气泡整段盖掉。
      if (store.sendingChatIds.has(chatId) || store.activeRuns[chatId]) return;
      void reloadChatHistory(chatId);
    };

    /** 记下这一眼看到的在跑作业；消失的补查一次终态。 */
    const applyLive = async (rows: JobBrief[]) => {
      setJobs(rows);
      const liveIds = new Set(rows.map((r) => r.job_id));
      const vanished = [...seenRef.current].filter((id) => !liveIds.has(id));
      seenRef.current = liveIds;
      // 消失的作业补查一次终态：跑完了就安静收场，没善终就把原因摆到台面上
      for (const id of vanished) {
        try {
          const final = await getJobApi(id);
          if (!current()) return;
          if (final.status !== 'completed') {
            setEnded((prev) => (prev.some((j) => j.job_id === id) ? prev : [...prev, final]));
          }
          // 作业进终态 = 计划栏没有理由再转圈。
          //
          // 交付轮（作业跑完后端自己发起的那一轮）会把清单更新到最终状态，但那要
          // 这个标签页正好在跟那条流才看得到；失联（interrupted）的作业更是连唤醒都
          // 不触发。所以这里先就地收尾——之后交付轮真来了，它的 plan_update 会覆盖
          // 这份状态（整份替换），不会互相打架。
          const pp = useChatStore.getState().planProgress[chatRef.current];
          if (pp && pp.source === 'agent' && !pp.done) {
            useChatStore
              .getState()
              .setPlanProgress(chatRef.current, { ...pp, done: true, updatedAt: Date.now() });
          }
        } catch {
          // 查不到就算了：宁可少说一句，也不要编一个结局
        }
      }
    };

    // 只有这条会话真的有作业时才走表：首屏回捞看到在跑的、流里出现 run_job / 作业进度、
    // 本会话一轮刚结束（作业可能就是这一轮提交的），才去看一眼；没有作业的会话不发任何轮询。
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
      catchUp: async () => {
        if (current()) await catchUpWithServer();
      },
    });

    // 刷新/切回会话后的第一眼：一次拿全量（含终态）。`ended` 只活在组件 state 里，重新挂载就清零——
    // 作业要是在页面不在的时候崩了，用户回来看到的是一条**什么都没有**的输入框，
    // 和"作业压根没跑过"完全无法区分。这一发把最近没善终的作业捞回来补上告警，
    // 顺带看出现在有没有在跑的作业，决定要不要开始走表。
    const seed = async () => {
      let all: JobBrief[];
      try {
        all = await listChatJobs(chatId, false);
      } catch {
        return; // 回捞失败：等流里的作业信号或下一轮结束再看
      }
      if (!current()) return;
      const cutoff = Date.now() - ENDED_LOOKBACK_MS;
      const stale = all.filter((j) => {
        if (j.status === 'completed' || j.status === 'pending' || j.status === 'running') return false;
        const ts = parseServerTime(j.completed_at || j.created_at);
        return Number.isFinite(ts) && ts >= cutoff;
      });
      if (stale.length > 0) {
        setEnded((prev) => {
          const known = new Set(prev.map((j) => j.job_id));
          return [...prev, ...stale.filter((j) => !known.has(j.job_id))];
        });
      }
      const live = all.filter((j) => j.status === 'pending' || j.status === 'running');
      if (live.length === 0) return;
      setJobs(live);
      seenRef.current = new Set(live.map((j) => j.job_id));
      poller.arm();
      // 作业在跑时顺带记下会话基准，之后的变化才能识别出来
      void catchUpWithServer();
    };
    void seed();

    const stopJobSignal = subscribeJobActivity((id) => {
      if (id === chatId) poller.wake();
    });
    let busy = (() => {
      const s = useChatStore.getState();
      return s.sendingChatIds.has(chatId) || !!s.activeRuns[chatId];
    })();
    const stopRunWatch = useChatStore.subscribe((s) => {
      const next = s.sendingChatIds.has(chatId) || !!s.activeRuns[chatId];
      if (busy && !next) poller.wake();
      busy = next;
    });
    const onVisibility = () => poller.visibilityChanged();
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      alive = false;
      poller.dispose();
      stopJobSignal();
      stopRunWatch();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [chatId, isDraft]);

  const onCancel = async (jobId: string) => {
    setCancelling(jobId);
    try {
      await cancelJobApi(jobId);
      setJobs((prev) => prev.filter((j) => j.job_id !== jobId));
    } catch {
      // 取消失败就让下一轮轮询把真实状态刷回来
    } finally {
      setCancelling('');
    }
  };

  return <>
    {/* 没善终的放最前面：用户得知道它停了、停在哪 */}
    {ended.map((job) => {
      const { total = 0, settled = 0 } = job.stats || {};
      return <ComposerStrip key={`ended-${job.job_id}`} icon={<CircleAlert />} title={job.name || t('批量作业')}
        error={<span title={job.error || undefined}>{[endedLabel(job), job.error].filter(Boolean).join('，')}</span>}
        detail={total > 0 ? `${settled}/${total}` : undefined}
        actions={<IconButton label={t('知道了')} icon={<X />}
          onClick={() => setEnded((prev) => prev.filter((j) => j.job_id !== job.job_id))} />} />;
    })}
    {jobs.map((job) => {
      const { total = 0, settled = 0, failed = 0 } = job.stats || {};
      const elapsed = elapsedLabel(job.started_at || job.created_at);
      return <ComposerStrip key={job.job_id} icon={<Spinner />} title={job.name || t('批量作业')}
        error={failed > 0 ? t('失败 {n}', { n: failed }) : undefined}
        detail={[total > 0 ? `${settled}/${total}` : phaseLabel(job), elapsed].filter(Boolean).join('，')}
        actions={<IconButton label={t('取消后台作业')} icon={<CircleStop />} disabled={cancelling === job.job_id}
          onClick={() => void onCancel(job.job_id)} />} />;
    })}
  </>;
}

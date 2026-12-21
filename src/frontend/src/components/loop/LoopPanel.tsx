import { useEffect, useRef, useState } from 'react';
import { Button, Input, InputNumber, message } from 'antd';
import { t } from '../../i18n';
import { useLoopStore } from '../../stores/loopStore';
import { createLoop, startLoop, steerLoop, cancelLoop, getLoopIterations } from '../../api';
import type { LoopItem, LoopIterationItem } from '../../types';
import { parseSSE } from '../../utils/sse';
import { ArrowLeft, Plus, X, Repeat } from 'lucide-react';
import { SkeletonLines } from '../common/LoadState';
import { Blank, IconButton, List, Row, Split } from '../ui';
import { Spinner, StepList } from '../chat/ComposerStrip';
import '../../styles/lab.css';

interface LoopEvent { type: string; seq?: number; name?: string; reason?: string; status?: string }

const STATUS: Record<string, string> = {
  running: t('运行中'), completed: t('已完成'), budget_exhausted: t('已达最大轮数'), cancelled: t('已停止'),
  awaiting_human: t('待处理'), interrupted: t('已中断'), failed: t('执行失败'),
};
const nameOf = (loop: LoopItem) => loop.title || loop.goal_spec?.objective?.slice(0, 40) || loop.loop_id;
const VERDICT: Record<string, string> = { pass: t('通过'), done: t('通过'), continue: t('继续') };

function eventText(event: LoopEvent): string {
  switch (event.type) {
    case 'iteration_started': return t('第 {seq} 轮开始', { seq: event.seq ?? '' });
    case 'loop_tool_call': return t('正在调用 {name}', { name: event.name ?? '' });
    case 'iteration_evaluated': return event.reason || t('第 {seq} 轮检查完', { seq: event.seq ?? '' });
    case 'loop_stagnation': return t('无进展，更换策略');
    case 'loop_awaiting_human': return t('待处理：{reason}', { reason: event.reason ?? '' });
    default: return event.reason ?? '';
  }
}

/** Goals handed over so far. */
function LoopList({ selectedId, runningId, onSelect }: { selectedId?: string; runningId?: string | null; onSelect: (id: string) => void }) {
  const { loops, loading, fetchLoops } = useLoopStore();
  useEffect(() => { void fetchLoops(); }, [fetchLoops]);
  if (!loops.length) return loading ? <SkeletonLines /> : <Blank icon={<Repeat />} title={t('暂无任务')} />;
  return <List>{loops.map(loop => <Row key={loop.loop_id} title={nameOf(loop)} selected={loop.loop_id === selectedId} onClick={() => onSelect(loop.loop_id)}
    end={loop.loop_id === runningId ? <Spinner /> : <>
      {loop.status === 'failed' ? <span className="jx-lab-error">{STATUS.failed}</span>
        : loop.status === 'running' ? t('第 {n} 轮，共 {max} 轮', { n: loop.iteration_count, max: loop.budget?.max_iters ?? '' })
        : [STATUS[loop.status], loop.final_score != null && t('{n} 分', { n: loop.final_score })].filter(Boolean).join(t('，'))}
      {loop.status === 'awaiting_human' && <i className="jx-navDot" />}
    </>} />)}</List>;
}

/** The run belongs to the page, so opening another goal does not lose the one in progress. */
function useLoopRun() {
  const refreshOne = useLoopStore(s => s.refreshOne);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [last, setLast] = useState<{ id: string; event: LoopEvent } | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const start = async (id: string) => {
    const abort = new AbortController();
    abortRef.current = abort;
    setRunningId(id); setLast(null);
    try {
      const response = await startLoop(id, { worker_max_iters: 15 }, abort.signal);
      for await (const event of parseSSE<LoopEvent>(response)) {
        setLast({ id, event });
        if (event.type === 'iteration_evaluated' || event.type === 'loop_completed') await refreshOne(id);
      }
    } catch (error) {
      if (!abort.signal.aborted) setLast({ id, event: { type: 'error', reason: error instanceof Error ? error.message : String(error) } });
    } finally {
      setRunningId(current => current === id ? null : current);
    }
  };
  const stop = async (id: string) => {
    try { await cancelLoop(id); abortRef.current?.abort(); }
    catch (error) { message.error(t('停止失败：{reason}', { reason: (error as Error).message })); }
  };
  return { runningId, last, start, stop };
}

export default function LoopPanel({ selectedId, onSelect, onBack }: { selectedId?: string; onSelect: (id?: string) => void; onBack: () => void }) {
  const loops = useLoopStore(s => s.loops);
  const { runningId, last, start, stop } = useLoopRun();
  const selected = loops.find(loop => loop.loop_id === selectedId);
  return <Split width={300} list={<div className="jx-lab-list">
    <header><IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} /><h1>{t('自主循环')}</h1>
      <IconButton label={t('新建任务')} icon={<Plus />} onClick={() => onSelect('new')} /></header>
    <LoopList selectedId={selectedId} runningId={runningId} onSelect={onSelect} />
  </div>}>
    {selectedId === 'new' ? <NewLoop onCreated={onSelect} onBack={() => onSelect()} />
      : selected && <LoopDetail key={selected.loop_id} loop={selected} running={runningId === selected.loop_id}
        last={last?.id === selected.loop_id ? last.event : null} onStart={start} onStop={stop} onBack={() => onSelect()} />}
  </Split>;
}

function NewLoop({ onCreated, onBack }: { onCreated: (id: string) => void; onBack: () => void }) {
  const fetchLoops = useLoopStore(s => s.fetchLoops);
  const [objective, setObjective] = useState('');
  const [criteria, setCriteria] = useState(['']);
  const [maxIters, setMaxIters] = useState(20);
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setBusy(true);
    try {
      const loop = await createLoop({
        title: objective.slice(0, 40),
        goal_spec: { objective, acceptance_criteria: criteria.map(line => line.trim()).filter(Boolean) },
        budget: { max_iters: maxIters },
      });
      await fetchLoops();
      onCreated(loop.loop_id);
    } catch (error) { message.error(t('创建失败：{reason}', { reason: (error as Error).message })); setBusy(false); }
  };
  return <article className="jx-lab-detail">
    <header><IconButton className="jx-lab-back" label={t('返回')} icon={<ArrowLeft />} onClick={onBack} /><h1>{t('新建自主循环任务')}</h1></header>
    <Input.TextArea autoFocus autoSize={{ minRows: 2, maxRows: 8 }} value={objective} placeholder={t('描述任务目标')} aria-label={t('目标')} onChange={event => setObjective(event.target.value)} />
    <div className="jx-loop-criteria">
      <h2>{t('验收标准')}</h2>
      {criteria.map((line, index) => <div key={index}>
        <Input value={line} aria-label={t('第 {n} 条', { n: index + 1 })} placeholder={index ? undefined : t('留空则自动生成')} onChange={event => setCriteria(criteria.map((item, i) => i === index ? event.target.value : item))} />
        {criteria.length > 1 && <IconButton label={t('删除')} icon={<X />} onClick={() => setCriteria(criteria.filter((_, i) => i !== index))} />}
      </div>)}
      <Button size="small" icon={<Plus />} onClick={() => setCriteria([...criteria, ''])}>{t('加一条')}</Button>
    </div>
    <div className="jx-loop-foot">{t('最多')}<InputNumber min={1} value={maxIters} aria-label={t('最多几轮')} onChange={value => setMaxIters(value ?? 20)} />{t('轮')}
      <Button type="primary" loading={busy} disabled={!objective.trim()} onClick={() => void create()}>{t('创建')}</Button></div>
  </article>;
}

function LoopDetail({ loop, running, last, onStart, onStop, onBack }: {
  loop: LoopItem; running: boolean; last: LoopEvent | null; onStart: (id: string) => Promise<void>; onStop: (id: string) => Promise<void>; onBack: () => void;
}) {
  const id = loop.loop_id;
  const [iterations, setIterations] = useState<LoopIterationItem[]>([]);
  const [steerText, setSteerText] = useState('');
  useEffect(() => {
    let live = true;
    getLoopIterations(id).then(items => { if (live) setIterations(items); }).catch(() => { if (live) setIterations([]); });
    return () => { live = false; };
  }, [id, loop.iteration_count]);
  const steer = async () => {
    if (!steerText.trim()) return;
    try { await steerLoop(id, steerText.trim()); setSteerText(''); }
    catch (error) { message.error((error as Error).message); }
  };
  const criteria = loop.goal_spec?.acceptance_criteria ?? [];
  return <article className="jx-lab-detail">
    <header>
      <IconButton className="jx-lab-back" label={t('返回')} icon={<ArrowLeft />} onClick={onBack} />
      <h1 title={loop.goal_spec?.objective}>{nameOf(loop)}</h1>
      {running ? <Button onClick={() => void onStop(id)}>{t('停下')}</Button>
        : loop.status !== 'completed' && <Button type="primary" onClick={() => void onStart(id)}>{loop.iteration_count ? t('继续') : t('开始')}</Button>}
    </header>
    {criteria.length > 0 && <StepList label={t('验收标准')} steps={criteria.map(title => ({ title, status: loop.status === 'completed' ? 'done' : 'pending' }))} />}
    {last ? <p className={last.type === 'error' ? 'is-error' : undefined} role="status">{running && <Spinner />}{eventText(last)}</p>
      : <p>{[STATUS[loop.status], loop.iteration_count > 0 && t('第 {n} 轮，共 {max} 轮', { n: loop.iteration_count, max: loop.budget?.max_iters ?? '' }),
        loop.tokens_spent > 0 && t('用量 {n}', { n: loop.tokens_spent.toLocaleString() })].filter(Boolean).join(t('，'))}</p>}
    {loop.result_summary && <p>{loop.result_summary}</p>}
    {running && <Input value={steerText} placeholder={t('追加要求（下一轮生效）')} aria-label={t('追加要求')} onChange={event => setSteerText(event.target.value)} onPressEnter={() => void steer()} />}
    {iterations.length > 0 && <div className="jx-loop-rounds">{[...iterations].reverse().map(round => <details key={round.seq}>
      <summary><span>{t('第 {n} 轮', { n: round.seq })}</span><span>{round.reasoning || VERDICT[round.verdict] || round.verdict}</span><small>{t('{n} 次工具', { n: round.tool_calls })}</small></summary>
      <p>{[VERDICT[round.verdict] ?? round.verdict, round.decided_by && t('由 {name} 判定', { name: round.decided_by }), t('用量 {n}', { n: round.tokens?.toLocaleString() ?? 0 })].filter(Boolean).join(t('，'))}</p>
    </details>)}</div>}
  </article>;
}

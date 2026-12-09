import { useCallback, useEffect, useState } from 'react';
import { Button, message } from 'antd';
import { approveMyEvolutionCandidate, getMyEvolutionCandidates } from '../../api';
import type { MyEvolutionCandidate } from '../../api';
import { t } from '../../i18n';
import { useCatalogStore } from '../../stores/catalogStore';
import { useChatStore } from '../../stores/chatStore';
import { TOOL_NAME_OVERRIDES } from '../../utils/constants';
import { AskCard, Blank } from '../ui';

const OPERATIONS: Record<string, string> = { new: '新增', create: '新增', patch: '改进', update: '改写', reweight: '调整先后', deprecate: '停用', merge: '合并' };
const isNew = (candidate: MyEvolutionCandidate) => ['new', 'create'].includes(candidate.operation);

type Change = MyEvolutionCandidate['change'];
const operationsOf = (change: Change) => 'type' in change && change.type === 'memory_ops' ? change.operations : [];
const namedOf = (change: Change) => 'type' in change && change.type !== 'memory_ops' ? change : undefined;

function titleOf(candidate: MyEvolutionCandidate): string {
  const operations = operationsOf(candidate.change);
  if (operations.length) return operations.length > 1 ? t('{text}，还有 {n} 条', { text: operations[0].text, n: operations.length - 1 }) : operations[0].text;
  return namedOf(candidate.change)?.display_name || candidate.summary || t('一项建议');
}
function kindOf(candidate: MyEvolutionCandidate): string {
  const kind = candidate.target_kind === 'memory' ? (isNew(candidate) ? t('新记忆') : t('改进记忆')) : isNew(candidate) ? t('新技能') : t('改进技能');
  return candidate.your_episodes ? t('{kind}，来自 {n} 次对话', { kind, n: candidate.your_episodes }) : kind;
}

/** 点「看看」展开：启用前能读到它会做什么、依据是什么。 */
function Detail({ candidate, busy, onApprove, onClose }: { candidate: MyEvolutionCandidate; busy: boolean; onApprove: () => void; onClose: () => void }) {
  const names = useChatStore(state => state.toolDisplayNames);
  const named = namedOf(candidate.change);
  const operations = operationsOf(candidate.change);
  const steps = named && 'steps' in named ? named.steps : named?.allowed_tools || candidate.tool_sequence || [];
  return <AskCard className="jx-suggestion" title={operations.length ? t('更新 {n} 条记忆', { n: operations.length }) : titleOf(candidate)} actions={<>
    <Button type="primary" loading={busy} onClick={onApprove}>{operations.length ? t('更新') : t('启用')}</Button><Button type="text" disabled={busy} onClick={onClose}>{t('暂不处理')}</Button></>}>
    {operations.map((operation, index) => <p key={index}>{operation.text} <small>{[t(OPERATIONS[operation.operation] || operation.operation), operation.reason].filter(Boolean).join(t('，'))}</small></p>)}
    {named?.description && <p>{named.description}</p>}
    {named && 'content' in named && named.content && <pre tabIndex={0} aria-label={t('技能全文')}>{named.content}</pre>}
    <p><small>{[!operations.length && candidate.summary !== titleOf(candidate) && candidate.summary,
      steps.length > 0 && t('步骤：{steps}', { steps: steps.map(tool => TOOL_NAME_OVERRIDES[tool] || names[tool] || tool).join('、') }),
      candidate.total_evidence > candidate.your_episodes && t('共 {n} 条依据', { n: candidate.total_evidence }),
      t(candidate.action_effect || '只对你生效')].filter(Boolean).join(t('，'))}</small></p>
  </AskCard>;
}

// The memory page can mount this more than once while it loads; those mounts share one request.
const SHARE_MS = 5_000;
let shared: { at: number; request: ReturnType<typeof getMyEvolutionCandidates> } | null = null;
function sharedCandidates(force: boolean) {
  if (force || !shared || Date.now() - shared.at > SHARE_MS) {
    const request = getMyEvolutionCandidates();
    shared = { at: Date.now(), request };
    request.catch(() => { if (shared?.request === request) shared = null; });
  }
  return shared.request;
}

/** 从你的对话里整理出来、你自己就能决定的建议。没有时不占位置。 */
export function Suggestions() {
  const [items, setItems] = useState<MyEvolutionCandidate[]>([]);
  const [error, setError] = useState('');
  const [open, setOpen] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback((force?: unknown) => { sharedCandidates(force === true).then(data => { setItems(data.candidates ?? []); setError(''); }).catch(() => setError(t('待确认的建议加载失败'))); }, []);
  useEffect(load, [load]);
  const opened = items.find(item => item.candidate_id === open);

  async function approve(candidate: MyEvolutionCandidate) {
    setBusy(true);
    try {
      await approveMyEvolutionCandidate(candidate.candidate_id);
      const memory = candidate.action === 'apply_memory';
      message.success(memory ? t('记忆已更新') : t('“{name}”已启用', { name: titleOf(candidate) }));
      setItems(list => list.filter(item => item.candidate_id !== candidate.candidate_id));
      shared = null;
      // 新技能在能力中心里，不重新读取会一直显示启用前的清单。
      if (!memory) void useCatalogStore.getState().fetchCatalog();
    } catch (exc) {
      // 后端会说明为什么不行（已启用过、要管理员审批），原样给用户看。
      const detail = exc instanceof Error ? exc.message : '';
      message.error(detail && !detail.startsWith('API Error') ? detail : t('启用失败，请重试'));
    } finally { setBusy(false); }
  }
  if (error) return <Blank inline error title={error} onRetry={() => load(true)} />;
  if (!items.length) return null;
  if (opened) return <Detail key={opened.candidate_id} candidate={opened} busy={busy} onApprove={() => void approve(opened)} onClose={() => setOpen('')} />;
  return <AskCard className="jx-suggestions" title={t('{n} 项建议待确认', { n: items.length })}>
    {items.map(item => <div key={item.candidate_id}><span>{titleOf(item)}</span><small>{kindOf(item)}</small><Button size="small" onClick={() => setOpen(item.candidate_id)}>{t('查看')}</Button></div>)}
  </AskCard>;
}

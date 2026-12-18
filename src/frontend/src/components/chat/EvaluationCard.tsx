import { useEffect, useRef, useState } from 'react';
import { Button, Input, message } from 'antd';
import { Check } from 'lucide-react';
import { t } from '../../i18n';
import {
  isCurrentReason, type EvaluationReason, type EvaluationRecord, type EvaluationVerdict,
} from '../../api/evaluation';
import { useEvaluationStore } from '../../stores/evaluationStore';
import { EVALUATION_REASON_LABEL as REASON_LABELS, EVALUATION_REASONS } from '../../constants/chat';

/** 对话里用口语；后台统计仍用 满意 / 需修改 / 不满意。 */
const VERDICT_WORDS: Record<EvaluationVerdict, string> = { adopt: t('满意'), revise: t('需修改'), reject: t('不满意') };
const VERDICT_ORDER: readonly EvaluationVerdict[] = ['adopt', 'revise', 'reject'];

interface EvaluationCardProps {
  chatId: string;
  messageId: string;
}

/**
 * Evaluation card under an assistant answer: one click on 满意 / 需修改 / 不满意 records the
 * verdict, and 不满意 then offers reason dimensions and a note. 需修改 asks for a note instead
 * (required, no reason chips): the verdict is only saved together with that note.
 */
export function EvaluationCard({ chatId, messageId }: EvaluationCardProps) {
  const record = useEvaluationStore((s) => s.records[messageId]);
  const submit = useEvaluationStore((s) => s.submit);
  const [detailOpen, setDetailOpen] = useState(false);
  const [reasons, setReasons] = useState<EvaluationReason[]>([]);
  const [comment, setComment] = useState('');
  const [saving, setSaving] = useState(false);
  /** 需修改 picked but not yet submitted: it needs the note first. */
  const [draftVerdict, setDraftVerdict] = useState<EvaluationVerdict | null>(null);
  const detailRef = useRef<HTMLDivElement>(null);

  // Editing the details starts from what was saved.
  useEffect(() => {
    if (!detailOpen) return;
    // Retired reasons are not offered any more, so editing starts from the current ones only.
    setReasons((record?.reasons ?? []).filter(isCurrentReason));
    setComment(record?.comment ?? '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailOpen]);

  // The details open below the answer, often past the fold: bring the submit row into view.
  useEffect(() => {
    if (!detailOpen) return;
    const frame = requestAnimationFrame(() => {
      detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
    return () => cancelAnimationFrame(frame);
  }, [detailOpen]);

  const save = async (next: EvaluationRecord) => {
    setSaving(true);
    try {
      await submit(chatId, messageId, next);
      return true;
    } catch (error) {
      const reason = error instanceof Error ? error.message : t('网络异常');
      void message.error(t('评价没有保存：{reason}，请稍后再试', { reason }));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const pick = async (verdict: EvaluationVerdict) => {
    if (saving) return;
    // 需修改 is worthless without saying what to change: open the note and save both at once.
    if (verdict === 'revise' && record?.verdict !== 'revise') {
      setDraftVerdict('revise');
      setDetailOpen(true);
      return;
    }
    setDraftVerdict(null);
    const keepDetails = record && record.verdict !== 'adopt' && verdict !== 'adopt';
    const ok = await save({
      verdict,
      reasons: keepDetails ? record.reasons : [],
      comment: keepDetails ? record.comment : '',
    });
    if (ok) setDetailOpen(verdict !== 'adopt');
  };

  const toggleReason = (reason: EvaluationReason) => {
    setReasons((current) => (current.includes(reason)
      ? current.filter((r) => r !== reason)
      : EVALUATION_REASONS.filter((r) => r === reason || current.includes(r))));
  };

  const closeDetails = () => {
    setDetailOpen(false);
    setDraftVerdict(null);
  };

  const saveDetails = async () => {
    const target = draftVerdict ?? record?.verdict;
    if (!target || target === 'adopt') return;
    if (target === 'revise' && !comment.trim()) return;
    if (await save({ verdict: target, reasons: target === 'revise' ? [] : reasons, comment })) {
      closeDetails();
    }
  };

  const verdict = record?.verdict;
  /** What the buttons and the open details show: an unsaved 需修改 wins over the saved verdict. */
  const shown = draftVerdict ?? verdict;
  const isRevise = shown === 'revise';
  const commentMissing = isRevise && !comment.trim();
  const summary = record && record.verdict !== 'adopt'
    ? [record.reasons.map((r) => REASON_LABELS[r]).join('、'), record.comment].filter(Boolean).join(' · ')
    : '';

  if (record && !detailOpen) {
    return <section className="jx-evalCard is-done" aria-label={t('评价这个回答')} data-evaluated="true" data-eval-message={messageId}>
      <span>{[VERDICT_WORDS[record.verdict], summary].filter(Boolean).join('，')}</span>
      <Button type="text" size="small" onClick={() => setDetailOpen(true)}>{t('修改')}</Button>
    </section>;
  }
  return <section className="jx-evalCard" aria-label={t('评价这个回答')} data-evaluated={verdict ? 'true' : 'false'} data-eval-message={messageId}>
    <div className="jx-evalCard-row jx-evalCard-head" role="group" aria-label={t('评价')}>
      <span>{t('评价此回答')}</span>
      {VERDICT_ORDER.map((v) => <Button key={v} type="text" size="small" className={shown === v ? 'is-on' : undefined}
        aria-pressed={shown === v} disabled={saving} onClick={() => { void pick(v); }}>{VERDICT_WORDS[v]}</Button>)}
    </div>
    {detailOpen && shown && shown !== 'adopt' && <div ref={detailRef} className="jx-evalCard-detail">
      {!isRevise && <div className="jx-evalCard-row" role="group" aria-label={t('主要问题（可多选）')}>
        {EVALUATION_REASONS.map((r) => <Button key={r} className={`jx-evalCard-reason${reasons.includes(r) ? ' is-picked' : ''}`}
          aria-pressed={reasons.includes(r)} icon={reasons.includes(r) ? <Check /> : undefined} onClick={() => toggleReason(r)}>{REASON_LABELS[r]}</Button>)}
      </div>}
      <Input.TextArea autoSize={{ minRows: isRevise ? 2 : 1, maxRows: 6 }} autoFocus={isRevise} aria-required={isRevise} maxLength={2000}
        value={comment} onChange={(event) => setComment(event.target.value)}
        placeholder={isRevise ? t('请输入正确内容') : t('补充说明（选填）')} aria-label={isRevise ? t('请输入正确内容') : t('补充说明（选填）')} />
      <div className="jx-evalCard-row">
        <Button type="primary" loading={saving} disabled={commentMissing} onClick={() => { void saveDetails(); }}>{t('提交')}</Button>
        <Button type="text" onClick={closeDetails}>{draftVerdict ? t('取消') : t('跳过')}</Button>
      </div>
    </div>}
  </section>;
}

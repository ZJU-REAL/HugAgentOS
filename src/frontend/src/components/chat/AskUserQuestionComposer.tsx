import { useEffect, useMemo, useRef, useState, type ChangeEvent, type KeyboardEvent } from 'react';
import { Button, Checkbox, message } from 'antd';
import { ArrowRight, ChevronDown, Pencil } from 'lucide-react';
import { useConversationChatId } from '../../hooks/useConversationChatId';
import { answerUserQuestion, cancelUserQuestion } from '../../api';
import { useUIStore } from '../../stores';
import { AskCard, IconButton } from '../ui';
import type { UserQuestionAnswer, UserQuestionItem, UserQuestionRequest } from '../../types';
import { t } from '../../i18n';

interface AnswerDraft { selected: string[]; custom: string; skipped: boolean; }
type Feedback = '' | 'unanswered' | 'incomplete';

const EMPTY_DRAFT: AnswerDraft = { selected: [], custom: '', skipped: false };
const isAnswered = (d: AnswerDraft | undefined) => !!(d && (d.selected.length > 0 || d.custom.trim().length > 0));
const isComplete = (d: AnswerDraft | undefined) => !!d && (d.skipped || isAnswered(d));

function AnswerField(props: {
  value: string; placeholder: string; disabled: boolean; autoFocus?: boolean;
  onChange: (e: ChangeEvent<HTMLTextAreaElement>) => void; onKeyDown: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
}) {
  return (
    <div className="jx-answerField">
      <div aria-hidden>{`${props.value}\n`}</div>
      <textarea className="jx-answerField-input" autoFocus={props.autoFocus} rows={1} maxLength={2000}
        value={props.value} disabled={props.disabled} placeholder={props.placeholder} onChange={props.onChange} onKeyDown={props.onKeyDown} />
    </div>
  );
}

export function AskUserQuestionComposer() {
  const currentChatId = useConversationChatId();
  const request = useUIStore((s) => s.pendingUserQuestions[currentChatId]?.[0]);
  const resolveRequest = useUIStore((s) => s.resolvePendingUserQuestion);
  return request ? <RequestComposer key={`${currentChatId}:${request.requestId}`} chatId={currentChatId} request={request} resolveRequest={resolveRequest} /> : null;
}

function RequestComposer({ chatId, request, resolveRequest }: {
  chatId: string; request: UserQuestionRequest; resolveRequest: (chatId: string, requestId: string) => void;
}) {
  const [questionIndex, setQuestionIndex] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, AnswerDraft>>({});
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>('');
  const [minimized, setMinimized] = useState(false);
  const panelRef = useRef<HTMLDivElement>(null);

  const questions = request.questions;
  const question = questions[questionIndex] as UserQuestionItem | undefined;
  const draft = question ? drafts[question.id] ?? EMPTY_DRAFT : EMPTY_DRAFT;
  const hasOptions = !!question && question.options.length > 0;
  const multiSelect = !!question?.multiSelect;

  useEffect(() => {
    if (minimized) return undefined;
    const frame = window.requestAnimationFrame(() => panelRef.current?.querySelector<HTMLElement>('[data-question-focus="true"]')?.focus());
    return () => window.cancelAnimationFrame(frame);
  }, [questionIndex, minimized]);

  const buildAnswers = useMemo(() => (
    (answerDrafts: Record<string, AnswerDraft>): UserQuestionAnswer[] => questions.map((item) => {
      const d = answerDrafts[item.id] ?? EMPTY_DRAFT;
      const custom = d.custom.trim();
      return { id: item.id, selected: custom && !item.multiSelect ? [] : d.selected, ...(custom ? { custom } : {}), ...(d.skipped ? { skipped: true } : {}) };
    })
  ), [questions]);

  if (!question) return null;

  const goTo = (index: number) => { setQuestionIndex(index); setFeedback(''); };
  const updateDraft = (patch: Partial<AnswerDraft>) => {
    setFeedback('');
    setDrafts((cur) => ({ ...cur, [question.id]: { ...(cur[question.id] ?? EMPTY_DRAFT), ...patch } }));
  };

  const submit = async (answerDrafts: Record<string, AnswerDraft>) => {
    const missing = questions.findIndex((item) => !isComplete(answerDrafts[item.id]));
    if (missing >= 0) { setQuestionIndex(missing); setFeedback('incomplete'); return; }
    if (busy) return;
    setBusy(true);
    try {
      const result = await answerUserQuestion(chatId, request.requestId, buildAnswers(answerDrafts));
      resolveRequest(chatId, request.requestId);
      if (result.stale) {
        message.warning(result.message || (result.chat_interrupted ? t('上次会话因服务端重启未完成，请重新发送您的消息') : t('该问题已过期，无需再回答。')));
      }
    } catch (error: unknown) {
      message.error(t('提交失败：{msg}', { msg: error instanceof Error ? error.message : String(error) }));
    } finally { setBusy(false); }
  };

  const advance = (nextDrafts: Record<string, AnswerDraft> = drafts) => {
    if (questionIndex < questions.length - 1) goTo(questionIndex + 1); else void submit(nextDrafts);
  };

  const toggleOption = (optionId: string) => {
    if (busy) return;
    if (multiSelect) {
      updateDraft({ selected: draft.selected.includes(optionId) ? draft.selected.filter((id) => id !== optionId) : [...draft.selected, optionId], skipped: false });
      return;
    }
    setDrafts({ ...drafts, [question.id]: { selected: [optionId], custom: '', skipped: false } });
    setFeedback('');
    if (questionIndex < questions.length - 1) goTo(questionIndex + 1);
  };

  const continueFlow = () => {
    if (busy) return;
    if (!isAnswered(drafts[question.id])) { setFeedback('unanswered'); return; }
    advance();
  };

  const skip = () => {
    if (busy) return;
    const nextDrafts = { ...drafts, [question.id]: { selected: [], custom: '', skipped: true } };
    setDrafts(nextDrafts); setFeedback(''); advance(nextDrafts);
  };

  const cancel = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await cancelUserQuestion(chatId, request.requestId);
      resolveRequest(chatId, request.requestId);
      message.info(result.message || t('已取消本次提问，助手会根据已有信息继续。'));
    } catch (error: unknown) {
      message.error(t('取消失败：{msg}', { msg: error instanceof Error ? error.message : String(error) }));
    } finally { setBusy(false); }
  };

  const isLast = questionIndex === questions.length - 1;
  const count = questions.length > 1 ? `${questionIndex + 1}/${questions.length}` : undefined;
  const title = <><span>{question.question}</span>{count && <small>{count}</small>}</>;

  if (minimized) {
    return <div ref={panelRef}><AskCard className="jx-question is-min" title={<>{title}<Button size="small" onClick={() => setMinimized(false)}>{t('回答')}</Button></>} /></div>;
  }

  const answerText = (item: UserQuestionItem) => {
    const ans = drafts[item.id];
    if (!ans || ans.skipped) return t('跳过');
    return [...item.options.filter((o) => ans.selected.includes(o.id)).map((o) => o.label), ans.custom.trim()].filter(Boolean).join('、');
  };
  const next = questions.slice(questionIndex + 1);
  const field = <AnswerField value={draft.custom} disabled={busy} autoFocus={!hasOptions}
    placeholder={hasOptions ? t('自定义回答') : feedback ? t('请输入回答或跳过') : t('请输入回答…')}
    onChange={(e) => updateDraft({ selected: multiSelect ? draft.selected : [], custom: e.target.value, skipped: false })}
    onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); continueFlow(); } }} />;

  return <div ref={panelRef} role="dialog" aria-label={question.question} aria-busy={busy}>
    <AskCard className="jx-question" title={<>{title}<IconButton label={t('收起提问')} icon={<ChevronDown />} disabled={busy} onClick={() => setMinimized(true)} /></>}
      actions={<>
        {(multiSelect || !hasOptions || isLast) && <Button type="primary" loading={busy} onClick={continueFlow}>{isLast ? t('提交') : t('确定')}</Button>}
        <Button type="text" disabled={busy} onClick={skip}>{t('跳过')}</Button>
        {next.length > 0 && <span className="jx-question-next">{t('后续问题：{list}', { list: next.map((i) => i.header || i.question).join('、') })}</span>}
        {feedback && <span className="jx-askError" role="status">{feedback === 'unanswered' ? t('请先作答，或跳过这一题。') : t('还有问题没有作答。')}</span>}
        <Button type="text" className="jx-question-cancel" disabled={busy} onClick={() => void cancel()}>{t('由助手决定')}</Button>
      </>}>
      {questions.slice(0, questionIndex).map((item, i) => <div key={item.id} className="jx-question-done">
        <span>{item.header || item.question}</span><strong>{answerText(item)}</strong>
        <IconButton label={t('修改此题')} icon={<Pencil />} disabled={busy} onClick={() => goTo(i)} />
      </div>)}
      {question.description && <p>{question.description}</p>}
      {hasOptions && <div className="jx-question-options" role={multiSelect ? 'group' : 'radiogroup'} aria-label={question.question}>
        {question.options.map((opt, i) => {
          const selected = draft.selected.includes(opt.id);
          const detail = [opt.recommended ? t('推荐') : '', opt.description].filter(Boolean).join('，');
          const copy = <><span>{opt.label}</span>{detail && <small>{detail}</small>}</>;
          return multiSelect
            ? <Checkbox key={opt.id} checked={selected} disabled={busy} onChange={() => toggleOption(opt.id)}>{copy}</Checkbox>
            : <button key={opt.id} type="button" className="jx-question-option" role="radio" aria-checked={selected} disabled={busy}
              data-question-focus={i === 0 ? 'true' : undefined} onClick={() => toggleOption(opt.id)}>
              <span className="jx-step-mark" aria-hidden="true">{i + 1}</span>{copy}
            </button>;
        })}
      </div>}
      {!hasOptions && <div className={`jx-question-answer${feedback ? ' is-error' : ''}`}>{field}</div>}
    </AskCard>
    {hasOptions && <div className="jx-composerWrap jx-question-custom">
      {field}
      <button type="button" className="jx-sendBtn" aria-label={isLast ? t('提交回答') : t('下一题')} disabled={busy || !draft.custom.trim()} onClick={continueFlow}><ArrowRight /></button>
    </div>}
  </div>;
}

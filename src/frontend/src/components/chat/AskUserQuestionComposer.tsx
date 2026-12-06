import { useConversationChatId } from '../../hooks/useConversationChatId';
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from 'react';
import { Button, Checkbox, message } from 'antd';
import { ArrowRight, ChevronDown, Pencil } from 'lucide-react';

import { answerUserQuestion, cancelUserQuestion } from '../../api';
import { useUIStore } from '../../stores';
import { AskCard, IconButton } from '../ui';
import type {
  UserQuestionAnswer,
  UserQuestionItem,
  UserQuestionRequest,
} from '../../types';
import { t } from '../../i18n';


interface AnswerDraft {
  selected: string[];
  custom: string;
  skipped: boolean;
}

interface RequestComposerProps {
  chatId: string;
  request: UserQuestionRequest;
  resolveRequest: (chatId: string, requestId: string) => void;
}

/** Inline validation feedback; network failures still surface as toasts. */
type Feedback = '' | 'unanswered' | 'incomplete';

const EMPTY_DRAFT: AnswerDraft = { selected: [], custom: '', skipped: false };

function isAnswered(draft: AnswerDraft | undefined): boolean {
  return !!(draft && (draft.selected.length > 0 || draft.custom.trim().length > 0));
}

function isComplete(draft: AnswerDraft | undefined): boolean {
  return !!draft && (draft.skipped || isAnswered(draft));
}

interface AnswerFieldProps {
  value: string;
  placeholder: string;
  disabled: boolean;
  autoFocus?: boolean;
  onChange: (event: ChangeEvent<HTMLTextAreaElement>) => void;
  onKeyDown: (event: KeyboardEvent<HTMLTextAreaElement>) => void;
}

/**
 * Auto-growing free-text answer: a textarea stacked over a hidden mirror that
 * owns the height, so a long answer soft-wraps instead of scrolling a fixed
 * box. Mirror and textarea must keep identical type, padding and wrapping —
 * a mismatch makes the box the wrong height for the text being typed.
 */
function AnswerField(props: AnswerFieldProps) {
  return (
    <div className="jx-answerField">
      <div aria-hidden>{`${props.value}\n`}</div>
      <textarea
        className="jx-answerField-input"
        autoFocus={props.autoFocus}
        rows={1}
        maxLength={2000}
        value={props.value}
        disabled={props.disabled}
        placeholder={props.placeholder}
        onChange={props.onChange}
        onKeyDown={props.onKeyDown}
      />
    </div>
  );
}

/**
 * Resident composer for model-initiated questions.
 *
 * The keyed inner component isolates async state between chats and FIFO
 * requests. Server-owned POST/SSE/pending responses all resolve the exact
 * request id; no synthetic continuation message is sent.
 */
export function AskUserQuestionComposer() {
  const currentChatId = useConversationChatId();
  const request = useUIStore(
    (state) => state.pendingUserQuestions[currentChatId]?.[0],
  );
  const resolveRequest = useUIStore((state) => state.resolvePendingUserQuestion);

  if (!request) return null;
  return (
    <RequestComposer
      key={`${currentChatId}:${request.requestId}`}
      chatId={currentChatId}
      request={request}
      resolveRequest={resolveRequest}
    />
  );
}

function RequestComposer({ chatId, request, resolveRequest }: RequestComposerProps) {
  const [questionIndex, setQuestionIndex] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, AnswerDraft>>({});
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>('');
  // Collapsed to the header strip so the conversation above stays readable
  // while the user decides; drafts survive because the state lives here.
  const [minimized, setMinimized] = useState(false);
  const panelRef = useRef<HTMLDivElement>(null);

  const questions = request.questions;
  const question = questions[questionIndex] as UserQuestionItem | undefined;
  const draft = question ? drafts[question.id] ?? EMPTY_DRAFT : EMPTY_DRAFT;
  const hasOptions = !!question && question.options.length > 0;
  const multiSelect = !!question?.multiSelect;

  useEffect(() => {
    if (minimized) return undefined;
    const frame = window.requestAnimationFrame(() => {
      panelRef.current
        ?.querySelector<HTMLElement>('[data-question-focus="true"]')
        ?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [questionIndex, minimized]);

  const buildAnswers = useMemo(() => (
    (answerDrafts: Record<string, AnswerDraft>): UserQuestionAnswer[] => questions.map((item) => {
      const itemDraft = answerDrafts[item.id] ?? EMPTY_DRAFT;
      const custom = itemDraft.custom.trim();
      return {
        id: item.id,
        // A custom answer supplements checked labels on a multi-select
        // question, but replaces the choice on a single-select one.
        selected: custom && !item.multiSelect ? [] : itemDraft.selected,
        ...(custom ? { custom } : {}),
        ...(itemDraft.skipped ? { skipped: true } : {}),
      };
    })
  ), [questions]);

  if (!question) return null;

  const updateDraft = (patch: Partial<AnswerDraft>) => {
    setFeedback('');
    setDrafts((current) => ({
      ...current,
      [question.id]: { ...(current[question.id] ?? EMPTY_DRAFT), ...patch },
    }));
  };

  const submit = async (answerDrafts: Record<string, AnswerDraft>) => {
    const missing = questions.findIndex((item) => !isComplete(answerDrafts[item.id]));
    if (missing >= 0) {
      setQuestionIndex(missing);
      setFeedback('incomplete');
      return;
    }
    if (busy) return;
    setBusy(true);
    try {
      const result = await answerUserQuestion(
        chatId,
        request.requestId,
        buildAnswers(answerDrafts),
      );
      // The POST response is itself server-authoritative: a successful claim
      // atomically removed this request. SSE and periodic pending snapshots
      // provide the equivalent terminal signal to other tabs.
      resolveRequest(chatId, request.requestId);
      if (result.stale) {
        message.warning(
          result.message
          || (result.chat_interrupted
            ? t('上次会话因服务端重启未完成，请重新发送您的消息')
            : t('该问题已过期，无需再回答。')),
        );
        return;
      }
    } catch (error: unknown) {
      message.error(
        t('提交失败：{msg}', {
          msg: error instanceof Error ? error.message : String(error),
        }),
      );
    } finally {
      setBusy(false);
    }
  };

  const goTo = (index: number) => {
    setQuestionIndex(index);
    setFeedback('');
  };

  const advance = (nextDrafts: Record<string, AnswerDraft> = drafts) => {
    if (questionIndex < questions.length - 1) {
      goTo(questionIndex + 1);
      return;
    }
    void submit(nextDrafts);
  };

  const toggleOption = (optionId: string) => {
    if (busy) return;
    if (multiSelect) {
      updateDraft({
        selected: draft.selected.includes(optionId)
          ? draft.selected.filter((id) => id !== optionId)
          : [...draft.selected, optionId],
        skipped: false,
      });
      return;
    }
    const nextDrafts = {
      ...drafts,
      [question.id]: { selected: [optionId], custom: '', skipped: false },
    };
    setDrafts(nextDrafts);
    setFeedback('');
    // A single choice is the whole answer: move on rather than making the
    // user confirm what they just clicked.
    if (questionIndex < questions.length - 1) goTo(questionIndex + 1);
  };

  const continueFlow = () => {
    if (busy) return;
    if (!isAnswered(drafts[question.id])) {
      setFeedback('unanswered');
      return;
    }
    advance();
  };

  const skip = () => {
    if (busy) return;
    const nextDrafts = {
      ...drafts,
      [question.id]: { selected: [], custom: '', skipped: true },
    };
    setDrafts(nextDrafts);
    setFeedback('');
    advance(nextDrafts);
  };

  const cancel = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await cancelUserQuestion(chatId, request.requestId);
      resolveRequest(chatId, request.requestId);
      message.info(result.message || t('已取消本次提问，助手会根据已有信息继续。'));
    } catch (error: unknown) {
      message.error(
        t('取消失败：{msg}', {
          msg: error instanceof Error ? error.message : String(error),
        }),
      );
    } finally {
      setBusy(false);
    }
  };

  const draftCustom = (event: ChangeEvent<HTMLTextAreaElement>) => {
    updateDraft({
      selected: multiSelect ? draft.selected : [],
      custom: event.target.value,
      skipped: false,
    });
  };

  const onFieldKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key !== 'Enter'
      || event.shiftKey
    ) return;
    event.preventDefault();
    continueFlow();
  };

  const isLast = questionIndex === questions.length - 1;
  const count = questions.length > 1 ? `${questionIndex + 1}/${questions.length}` : undefined;
  const title = <><span>{question.question}</span>{count && <small>{count}</small>}</>;

  if (minimized) {
    return <div ref={panelRef}><AskCard className="jx-question is-min" title={<>{title}
      <Button size="small" onClick={() => setMinimized(false)}>{t('回答')}</Button></>} /></div>;
  }

  const answerText = (item: UserQuestionItem) => {
    const answer = drafts[item.id];
    if (!answer || answer.skipped) return t('跳过');
    return [...item.options.filter((option) => answer.selected.includes(option.id)).map((option) => option.label), answer.custom.trim()]
      .filter(Boolean).join('、');
  };
  const next = questions.slice(questionIndex + 1);
  const field = <AnswerField value={draft.custom} disabled={busy} autoFocus={!hasOptions}
    placeholder={hasOptions ? t('自定义回答') : feedback ? t('请输入回答或跳过') : t('请输入回答…')}
    onChange={draftCustom} onKeyDown={onFieldKeyDown} />;

  return <div ref={panelRef} role="dialog" aria-label={question.question} aria-busy={busy}>
    <AskCard className="jx-question" title={<>{title}
      <IconButton label={t('收起提问')} icon={<ChevronDown />} disabled={busy} onClick={() => setMinimized(true)} /></>}
      actions={<>
        {(multiSelect || !hasOptions || isLast) && <Button type="primary" loading={busy} onClick={continueFlow}>
          {isLast ? t('提交') : t('确定')}
        </Button>}
        <Button type="text" disabled={busy} onClick={skip}>{t('跳过')}</Button>
        {next.length > 0 && <span className="jx-question-next">{t('后续问题：{list}', { list: next.map((item) => item.header || item.question).join('、') })}</span>}
        {feedback && <span className="jx-askError" role="status">{feedback === 'unanswered' ? t('请先作答，或跳过这一题。') : t('还有问题没有作答。')}</span>}
        <Button type="text" className="jx-question-cancel" disabled={busy} onClick={() => void cancel()}>{t('由助手决定')}</Button>
      </>}>
      {questions.slice(0, questionIndex).map((item, index) => <div key={item.id} className="jx-question-done">
        <span>{item.header || item.question}</span><strong>{answerText(item)}</strong>
        <IconButton label={t('修改此题')} icon={<Pencil />} disabled={busy} onClick={() => goTo(index)} />
      </div>)}
      {question.description && <p>{question.description}</p>}
      {hasOptions && <div className="jx-question-options" role={multiSelect ? 'group' : 'radiogroup'} aria-label={question.question}>
        {question.options.map((option, index) => {
          const selected = draft.selected.includes(option.id);
          const detail = [option.recommended ? t('推荐') : '', option.description].filter(Boolean).join('，');
          const copy = <><span>{option.label}</span>{detail && <small>{detail}</small>}</>;
          return multiSelect
            ? <Checkbox key={option.id} checked={selected} disabled={busy} onChange={() => toggleOption(option.id)}>{copy}</Checkbox>
            : <button key={option.id} type="button" className="jx-question-option" role="radio" aria-checked={selected} disabled={busy}
              data-question-focus={index === 0 ? 'true' : undefined} onClick={() => toggleOption(option.id)}>
              <span className="jx-step-mark" aria-hidden="true">{index + 1}</span>{copy}
            </button>;
        })}
      </div>}
      {!hasOptions && <div className={`jx-question-answer${feedback ? ' is-error' : ''}`}>{field}</div>}
    </AskCard>
    {hasOptions && <div className="jx-composerWrap jx-question-custom">
      {field}
      <button type="button" className="jx-sendBtn" aria-label={isLast ? t('提交回答') : t('下一题')}
        disabled={busy || !draft.custom.trim()} onClick={continueFlow}><ArrowRight /></button>
    </div>}
  </div>;
}

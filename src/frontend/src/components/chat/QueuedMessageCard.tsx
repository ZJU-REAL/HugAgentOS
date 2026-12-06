import { useState } from 'react';
import { Button } from 'antd';
import { CornerDownRight, Pencil, X } from 'lucide-react';
import { IconButton } from '../ui';
import type { QueuedChatMessage } from '../../stores/chatStore';
import { t } from '../../i18n';
import { chatInvocationMessageProps, hasChatInvocation } from '../../utils/chatInvocation';
import { RichTextField } from './RichTextField';
import { InvocationBadges } from './InvocationBadges';
import { ComposerStrip, Spinner } from './ComposerStrip';

interface QueuedMessageCardProps {
  queued: QueuedChatMessage;
  running: boolean;
  canSteer: boolean;
  onSteer: () => void;
  onDelete: () => void;
  onEdit: (content: string) => void;
}

/** 说完就排着：移上去能现在就发、改、取消。 */
export function QueuedMessageCard({ queued, running, canSteer, onSteer, onDelete, onEdit }: QueuedMessageCardProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const save = () => {
    const next = draft?.trim();
    if (!next) return;
    onEdit(next);
    setDraft(null);
  };
  if (draft !== null) {
    return <div className="jx-strip jx-queueEdit">
      <CornerDownRight />
      <RichTextField className="jx-queuedMessage-editor" label={t('编辑消息')} value={draft} onChange={setDraft}
        onSubmit={save} onCancel={() => setDraft(null)} />
      <Button type="text" size="small" onClick={() => setDraft(null)}>{t('取消')}</Button>
      <Button type="primary" size="small" disabled={!draft.trim()} onClick={save}>{t('保存')}</Button>
    </div>;
  }
  const waiting = running && (!canSteer || hasChatInvocation(queued.invocation));
  const idle = queued.status === 'queued';
  return <div className="jx-queuedMessage jx-revealHost">
    <ComposerStrip revealActions
      icon={idle ? <CornerDownRight /> : <Spinner />}
      title={<><InvocationBadges {...chatInvocationMessageProps(queued.invocation ?? {})} /><span title={queued.content}>{queued.content}</span></>}
      detail={!idle ? (queued.status === 'steering' ? t('正在插入') : t('正在继续执行')) : waiting ? t('本轮结束后发送') : undefined}
      actions={queued.status !== 'applied' && <>
        {idle && !waiting && <Button size="small" onClick={onSteer}
          title={running ? t('中止正在执行的工具，立即发送给模型') : undefined}>{t('立即发送')}</Button>}
        {idle && <IconButton label={t('编辑消息')} icon={<Pencil />} onClick={() => setDraft(queued.content)} />}
        <IconButton label={t('删除待发送消息')} icon={<X />} onClick={onDelete} />
      </>} />
  </div>;
}

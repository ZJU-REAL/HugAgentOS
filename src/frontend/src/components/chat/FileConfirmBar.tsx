import { useState } from 'react';
import { Button, Checkbox, message } from 'antd';
import { useConversationChatId } from '../../hooks/useConversationChatId';
import { useUIStore } from '../../stores';
import { confirmFileWrite } from '../../api';
import { AskCard } from '../ui';
import type { FileConfirmDecision, FileConfirmInfo } from '../../types';
import { t } from '../../i18n';

interface Wording { title: (name: string) => string; yes: string; no: string; danger?: boolean }

const WORDING: Record<string, Wording> = {
  write: { title: (name) => t('保存“{name}”？', { name }), yes: t('保存'), no: t('拒绝') },
  edit: { title: (name) => t('修改“{name}”？', { name }), yes: t('修改'), no: t('拒绝') },
  delete: { title: (name) => t('删除“{name}”？', { name }), yes: t('删除'), no: t('拒绝'), danger: true },
  move: { title: (name) => t('移动“{name}”？', { name }), yes: t('移动'), no: t('拒绝') },
  mkdir: { title: (name) => t('新建文件夹“{name}”？', { name }), yes: t('新建'), no: t('拒绝') },
  cron_create: { title: () => t('新建定时任务？'), yes: t('新建定时任务'), no: t('拒绝') },
  cron_update: { title: () => t('修改定时任务？'), yes: t('修改'), no: t('拒绝') },
  cron_delete: { title: () => t('删除定时任务？'), yes: t('删除'), no: t('拒绝'), danger: true },
  local_exec: { title: () => t('在本机执行命令？'), yes: t('运行'), no: t('拒绝') },
  local_read: { title: (name) => t('读取本机文件“{name}”？', { name }), yes: t('读取'), no: t('拒绝') },
  local_write: { title: (name) => t('修改本机文件“{name}”？', { name }), yes: t('修改'), no: t('拒绝') },
};

const fileName = (path: string) => path.split('/').filter(Boolean).pop() || path;

/** 同一类文件写入可以一起确认；其他操作逐个问。 */
function groupOf(queue: FileConfirmInfo[]): FileConfirmInfo[] {
  const [head] = queue;
  const batchable = (head.op === 'write' || head.op === 'edit') && (!head.kind || head.kind === 'myspace');
  return batchable ? queue.filter((item) => item.kind === head.kind && (item.op === 'write' || item.op === 'edit')) : [head];
}

/**
 * 需要用户确认的操作，贴在输入框上面。
 *
 * 触发写入的工具协程此刻挂在后端等结果，原来的 SSE 流没有结束；这里的决定走旁路
 * `POST /file-confirm` 唤醒它，后续结果仍从原来那条流回来，不会重发消息。
 */
export function FileConfirmBar() {
  const chatId = useConversationChatId();
  const queue = useUIStore((s) => s.pendingConfirm[chatId]);
  const resolve = useUIStore((s) => s.resolvePendingConfirm);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<FileConfirmDecision | null>(null);
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(new Set());
  if (!queue?.length) return null;

  const items = groupOf(queue);
  const [head] = items;
  const many = items.length > 1;
  const isFile = !head.kind || head.kind === 'myspace' || head.op === 'local_read' || head.op === 'local_write';
  const wording: Wording = WORDING[head.op] ?? { title: () => t('允许“{name}”？', { name: head.op }), yes: t('允许'), no: t('不允许') };
  const chosen = items.filter((item) => !skipped.has(item.confirmId));

  const send = async (item: FileConfirmInfo, decision: FileConfirmDecision) => {
    const result = await confirmFileWrite(chatId, item.confirmId, decision);
    resolve(chatId, item.confirmId);
    if (result.stale) {
      if (result.chat_interrupted) message.warning({ content: result.message || t('上次会话因服务端重启未完成，请重新发送您的消息'), duration: 6 });
      else message.info(t('确认已超时'));
    } else if (decision === 'allow_session') {
      // 后端只放行同一权限域里的其他确认，没放行的要留着。
      for (const id of result.cascaded ?? []) resolve(chatId, id);
    }
  };
  const decide = async (decision: FileConfirmDecision) => {
    if (busy) return;
    setBusy(true);
    setFailed(null);
    try {
      if (decision === 'allow_session') await send(head, decision);
      else for (const item of items) await send(item, decision === 'allow' && skipped.has(item.confirmId) ? 'deny' : decision);
      setSkipped(new Set());
    } catch {
      setFailed(decision);
    } finally {
      setBusy(false);
    }
  };
  const toggle = (id: string) => setSkipped((current) => {
    const next = new Set(current);
    if (!next.delete(id)) next.add(id);
    return next;
  });

  return <AskCard className="jx-confirm" title={many ? t('保存 {n} 个文件？', { n: items.length }) : wording.title(fileName(head.logicalPath))}
    actions={<>
      <Button type="primary" danger={wording.danger} loading={busy} disabled={many && !chosen.length} onClick={() => { void decide('allow'); }}>
        {many ? t('保存 {n} 个文件', { n: chosen.length }) : wording.yes}
      </Button>
      <Button disabled={busy} onClick={() => { void decide('deny'); }}>{wording.no}</Button>
      <Button type="text" disabled={busy} onClick={() => { void decide('allow_session'); }}>{t('本对话内不再询问')}</Button>
      {failed && <span className="jx-askError" role="alert">{t('提交失败，网络连接中断')}
        <Button size="small" onClick={() => { void decide(failed); }}>{t('重试')}</Button></span>}
    </>}>
    {many ? items.map((item) => <Checkbox key={item.confirmId} checked={!skipped.has(item.confirmId)} disabled={busy}
      onChange={() => toggle(item.confirmId)}>
      <span title={item.logicalPath}>{fileName(item.logicalPath)}</span> <small>{item.op === 'write' ? t('新建') : t('修改')}</small>
    </Checkbox>)
      : isFile ? (head.logicalPath.includes('/') && <span className="jx-confirm-path">{head.logicalPath}</span>)
        : <pre className="jx-confirm-detail">{head.message || head.logicalPath}</pre>}
  </AskCard>;
}

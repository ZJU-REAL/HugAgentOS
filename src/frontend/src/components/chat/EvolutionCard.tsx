import { useState } from 'react';
import { Button, Input } from 'antd';
import { ChevronDown, ChevronRight, Pencil, Trash2 } from 'lucide-react';
import { deleteGraphRelation, deleteMemory, deleteProfileField, updateMemory, updateProfileField } from '../../api';
import { applySettlement, useEvolutionSettlement } from '../../hooks/useEvolutionSettlement';
import { IconButton } from '../ui';
import { t } from '../../i18n';
import type { EvolutionMemoryEntry, EvolutionSummary } from '../../types';

function MemoryRow({ entry, messageId, onChanged, onRemoved }: {
  entry: EvolutionMemoryEntry; messageId?: string; onChanged: (text: string) => void; onRemoved: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(entry.text);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<'save' | 'remove' | null>(null);
  const isProfile = entry.layer === 'L1', isGraph = entry.layer === 'L3';

  const save = async () => {
    const text = draft.trim();
    if (!text || text === entry.text) { setEditing(false); setDraft(entry.text); return; }
    if (isGraph) return;
    setBusy(true); setFailed(null);
    try {
      await (isProfile ? updateProfileField : updateMemory)(entry.handle, text, messageId);
      onChanged(text); setEditing(false);
    } catch { setFailed('save'); } finally { setBusy(false); }
  };

  const remove = async () => {
    setBusy(true); setFailed(null);
    try {
      await (isProfile ? deleteProfileField : isGraph ? deleteGraphRelation : deleteMemory)(entry.handle, messageId);
      onRemoved();
    } catch { setFailed('remove'); setBusy(false); }
  };

  const note = [entry.applies_to, entry.why].filter(Boolean).join('，');
  const error = failed && <span className="jx-askError" role="alert">{failed === 'save' ? t('保存失败') : t('删除失败')}
    <Button size="small" onClick={() => void (failed === 'save' ? save() : remove())}>{t('重试')}</Button></span>;
  if (editing) {
    return <li className="jx-memory-edit">
      <Input.TextArea autoFocus autoSize value={draft} disabled={busy} aria-label={t('编辑这条记忆')}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void save(); }
          if (e.key === 'Escape') { setEditing(false); setDraft(entry.text); }
        }} />
      <div>
        <Button type="primary" size="small" loading={busy} onClick={() => void save()}>{t('保存')}</Button>
        <Button type="text" size="small" disabled={busy} onClick={() => { setEditing(false); setDraft(entry.text); }}>{t('取消')}</Button>
        {error || (note && <small>{note}</small>)}
      </div>
    </li>;
  }
  return <li className="jx-memory-row jx-revealHost" title={note || undefined}>
    <span>{entry.text}</span>
    {!isGraph && <IconButton className="jx-reveal" label={t('编辑这条记忆')} icon={<Pencil />} disabled={busy} onClick={() => setEditing(true)} />}
    <IconButton className="jx-reveal" label={t('删除这条记忆')} icon={<Trash2 />} disabled={busy} onClick={() => void remove()} />
    {error}
  </li>;
}

export function EvolutionCard({ summary, chatId, messageId }: { summary: EvolutionSummary; chatId: string; messageId?: string }) {
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [removed, setRemoved] = useState<string[]>([]);
  const [open, setOpen] = useState(false);

  useEvolutionSettlement(messageId ?? summary?.message_id, summary?.state, (settled) => {
    const id = messageId ?? summary?.message_id ?? '';
    if (id) applySettlement(chatId, id, settled);
  });

  if (!summary || ['empty', 'pending', 'failed'].includes(summary.state) || summary.status === 'failed') return null;
  const entries = (summary.entries ?? []).filter((e) => !removed.includes(e.handle));
  if (!entries.length) return null;

  return <section className="jx-foldLine jx-memory">
    <button type="button" className="jx-foldLine-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
      {t('新增 {n} 条记忆', { n: entries.length })}{open ? <ChevronDown className="jx-chevron" /> : <ChevronRight className="jx-chevron" />}
    </button>
    {open && <ul>
      {entries.map((entry) => <MemoryRow key={entry.handle} entry={{ ...entry, text: edits[entry.handle] ?? entry.text }}
        messageId={messageId ?? summary.message_id}
        onChanged={(text) => setEdits((prev) => ({ ...prev, [entry.handle]: text }))}
        onRemoved={() => setRemoved((prev) => [...prev, entry.handle])} />)}
    </ul>}
  </section>;
}

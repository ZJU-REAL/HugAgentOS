import { Button, Input } from 'antd';
import { ChevronDown, ChevronRight, Pencil, Trash2 } from 'lucide-react';
import { useState } from 'react';

import {
  deleteGraphRelation,
  deleteMemory,
  deleteProfileField,
  updateMemory,
  updateProfileField,
} from '../../api';
import { useEvolutionSettlement, applySettlement } from '../../hooks/useEvolutionSettlement';
import { IconButton } from '../ui';
import { t } from '../../i18n';
import type { EvolutionMemoryEntry, EvolutionSummary } from '../../types';

interface EvolutionCardProps {
  summary: EvolutionSummary;
  chatId: string;
  messageId?: string;
}

/**
 * What this turn remembered — the only thing a turn can honestly claim to have
 * changed.
 *
 * Skills and orchestration policies are distilled in batch and reviewed in the
 * console; a conversation neither creates nor promotes one, and the skills it
 * used were already installed. Reporting those here announced an evolution on
 * every turn that opened a skill, which is how the card taught users to ignore
 * it.
 *
 * Every row is editable and deletable in place. A memory the user cannot fix at
 * the moment they see it wrong is one they stop trusting, and their only other
 * option — wiping the layer — is not a correction.
 */
function MemoryRow({
  entry,
  messageId,
  onChanged,
  onRemoved,
}: {
  entry: EvolutionMemoryEntry;
  messageId?: string;
  onChanged: (text: string) => void;
  onRemoved: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(entry.text);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<'save' | 'remove' | null>(null);

  const isProfile = entry.layer === 'L1';
  const isGraph = entry.layer === 'L3';

  const save = async () => {
    const text = draft.trim();
    if (!text || text === entry.text) {
      setEditing(false);
      setDraft(entry.text);
      return;
    }
    setBusy(true);
    setFailed(null);
    try {
      if (isProfile) {
        await updateProfileField(entry.handle, text, messageId);
      } else if (isGraph) {
        // Graph relations are triples. They can be removed and re-learned, but
        // free-text editing would make the relation shape ambiguous.
        return;
      } else {
        await updateMemory(entry.handle, text, messageId);
      }
      onChanged(text);
      setEditing(false);
    } catch {
      setFailed('save');
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    setFailed(null);
    try {
      if (isProfile) {
        await deleteProfileField(entry.handle, messageId);
      } else if (isGraph) {
        await deleteGraphRelation(entry.handle, messageId);
      } else {
        await deleteMemory(entry.handle, messageId);
      }
      onRemoved();
    } catch {
      setFailed('remove');
      setBusy(false);
    }
  };

  const note = [entry.applies_to, entry.why].filter(Boolean).join('，');
  const error = failed && <span className="jx-askError" role="alert">{failed === 'save' ? t('保存失败') : t('删除失败')}
    <Button size="small" onClick={() => { void (failed === 'save' ? save() : remove()); }}>{t('重试')}</Button></span>;
  if (editing) {
    return <li className="jx-memory-edit">
      <Input.TextArea autoFocus autoSize value={draft} disabled={busy} aria-label={t('编辑这条记忆')}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); void save(); }
          if (event.key === 'Escape') { setEditing(false); setDraft(entry.text); }
        }} />
      <div>
        <Button type="primary" size="small" loading={busy} onClick={() => { void save(); }}>{t('保存')}</Button>
        <Button type="text" size="small" disabled={busy} onClick={() => { setEditing(false); setDraft(entry.text); }}>{t('取消')}</Button>
        {error || (note && <small>{note}</small>)}
      </div>
    </li>;
  }
  return <li className="jx-memory-row jx-revealHost" title={note || undefined}>
    <span>{entry.text}</span>
    {!isGraph && <IconButton className="jx-reveal" label={t('编辑这条记忆')} icon={<Pencil />} disabled={busy} onClick={() => setEditing(true)} />}
    <IconButton className="jx-reveal" label={t('删除这条记忆')} icon={<Trash2 />} disabled={busy} onClick={() => { void remove(); }} />
    {error}
  </li>;
}

export function EvolutionCard({ summary, chatId, messageId }: EvolutionCardProps) {
  // Local overlay on top of the persisted summary, so an edit or delete shows
  // immediately instead of waiting for a refetch.
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [removed, setRemoved] = useState<string[]>([]);
  const [open, setOpen] = useState(false);

  // Settlement finishes after the stream closed; poll until it lands, then patch
  // the transcript. Nothing renders while it is pending.
  useEvolutionSettlement(messageId ?? summary?.message_id, summary?.state, (settled) => {
    const id = messageId ?? summary?.message_id ?? '';
    if (id) applySettlement(chatId, id, settled);
  });

  if (!summary || summary.state === 'empty' || summary.state === 'pending') return null;

  // A failed write is an internal condition the user cannot act on, so the card
  // stays away entirely instead of announcing it.
  if (summary.state === 'failed' || summary.status === 'failed') return null;

  const entries = (summary.entries ?? []).filter((e) => !removed.includes(e.handle));

  if (entries.length === 0) return null;

  return <section className="jx-foldLine jx-memory">
    <button type="button" className="jx-foldLine-toggle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
      {t('新增 {n} 条记忆', { n: entries.length })}{open ? <ChevronDown className="jx-chevron" /> : <ChevronRight className="jx-chevron" />}
    </button>
    {open && <ul>
      {entries.map((entry) => <MemoryRow key={entry.handle}
        entry={{ ...entry, text: edits[entry.handle] ?? entry.text }}
        messageId={messageId ?? summary.message_id}
        onChanged={(text) => setEdits((prev) => ({ ...prev, [entry.handle]: text }))}
        onRemoved={() => setRemoved((prev) => [...prev, entry.handle])} />)}
    </ul>}
  </section>;
}

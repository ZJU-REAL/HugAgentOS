import { useMemo, useState } from 'react';
import { Tooltip, message } from 'antd';
import { LockKeyhole, Pencil, Trash2 } from 'lucide-react';
import { updateMemory } from '../../api';
import type { MemoryItem } from '../../types';
import { formatDateKey } from '../../utils/date';
import { t } from '../../i18n';
import { Blank, IconButton, Section } from '../ui';
import { InlineEdit } from './InlineEdit';
import { useUndoableRemove } from './useUndoableRemove';
import './memory.css';

interface FactsListProps {
  items: MemoryItem[];
  onRemove: (id: string) => Promise<void>;
  onEdited?: () => void;
  emptyText?: string;
}

/** 置顶的「最近记下」放几条；总数不多时不单列。 */
const RECENT = 2;
const SECRECY: Record<string, string> = { internal: '内部', sensitive: '敏感，只有你的对话会用' };

function groupsOf(items: MemoryItem[]) {
  const when = (item: MemoryItem) => item.updated_at || item.created_at || '';
  const sorted = [...items].sort((a, b) => when(b).localeCompare(when(a)));
  const recent = sorted.length > RECENT * 3 ? sorted.slice(0, RECENT) : [];
  const groups = new Map<string, MemoryItem[]>();
  for (const item of sorted.slice(recent.length)) {
    const scope = item.applies_to?.trim() || '';
    const group = groups.get(scope);
    if (group) group.push(item); else groups.set(scope, [item]);
  }
  const rest = groups.get('');
  groups.delete('');
  const named = [...groups].map(([title, rows]) => ({ title, rows }));
  return [...(recent.length ? [{ title: t('最近记录'), rows: recent }] : []), ...named,
    ...(rest ? [{ title: named.length || recent.length ? t('其他') : '', rows: rest }] : [])];
}

function FactRow({ item, onRemove, onEdited }: { item: MemoryItem; onRemove: (id: string) => void; onEdited?: () => void }) {
  const [editing, setEditing] = useState(false);
  const [open, setOpen] = useState(false);
  const date = formatDateKey(item.updated_at);
  const detail = [item.why, (item.tags || []).join('、'), item.confidentiality === 'internal' ? t(SECRECY.internal) : '', date].filter(Boolean).join(t('，'));
  if (editing) return <li className="jx-memRow is-editing"><InlineEdit label={t('编辑这条记忆')} value={item.memory} onClose={() => setEditing(false)}
    onSave={async text => {
      try { await updateMemory(item.id, text); onEdited?.(); }
      catch (exc) { message.error(exc instanceof Error ? exc.message : t('保存失败，请重试')); throw exc; }
    }} /></li>;
  return <li className={'jx-memRow jx-revealHost' + (open ? ' is-open is-revealed' : '')}>
    <button type="button" className="jx-memText" aria-expanded={open} onClick={() => setOpen(value => !value)}>{item.memory}
      {item.confidentiality === 'sensitive' && <Tooltip title={t(SECRECY.sensitive)}><LockKeyhole className="jx-memLock" aria-label={t(SECRECY.sensitive)} /></Tooltip>}
    </button>
    <span className="jx-memRowActions jx-revealSwap">{/* layout-ok: two icon buttons inside one row */}
      <IconButton label={t('编辑这条记忆')} icon={<Pencil />} onClick={() => setEditing(true)} />
      <IconButton label={t('删除这条记忆')} icon={<Trash2 />} onClick={() => onRemove(item.id)} />
    </span>
    {detail && <small>{detail}</small>}
  </li>;
}

/** 记下的做法，按适用的事情分组。账号记忆和项目记忆共用。 */
export function FactsList({ items, onRemove, onEdited, emptyText = t('暂无记忆') }: FactsListProps) {
  const { hidden, ask } = useUndoableRemove(onRemove);
  const groups = useMemo(() => groupsOf(items.filter(item => !hidden.has(item.id))), [items, hidden]);
  if (!groups.length) return <Blank title={emptyText} />;
  return <div className="jx-memFacts">{groups.map(group => <Section key={group.title} title={group.title || undefined}>
    <ul>{group.rows.map(item => <FactRow key={item.id} item={item} onRemove={ask} onEdited={onEdited} />)}</ul>
  </Section>)}</div>;
}

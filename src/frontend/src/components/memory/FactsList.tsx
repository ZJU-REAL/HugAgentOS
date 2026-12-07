import { useMemo, useRef, useState } from 'react';
import { Pagination, Tooltip, message } from 'antd';
import { LockKeyhole, Pencil, Trash2 } from 'lucide-react';
import { updateMemory } from '../../api';
import type { MemoryItem } from '../../types';
import { useResetOnChange } from '../../hooks/useResetOnChange';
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
  /** 当前搜索词；变了就回到第一页。 */
  query?: string;
}

/** 置顶的「最近记下」放几条；总数不多时不单列。 */
const RECENT = 2;
/** 每页放几条记忆。 */
const PAGE_SIZE = 20;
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

/** 分好组后按条数切出一页；跨页的组在下一页重复组名。 */
function pageOf(groups: ReturnType<typeof groupsOf>, page: number) {
  const start = (page - 1) * PAGE_SIZE;
  const shown: typeof groups = [];
  let offset = 0;
  for (const group of groups) {
    const rows = group.rows.slice(Math.max(0, start - offset), Math.max(0, start + PAGE_SIZE - offset));
    if (rows.length) shown.push({ title: group.title, rows });
    offset += group.rows.length;
  }
  return shown;
}

/** 记下的做法，按适用的事情分组，分页显示。账号记忆和项目记忆共用。 */
export function FactsList({ items, onRemove, onEdited, emptyText = t('暂无记忆'), query = '' }: FactsListProps) {
  const { hidden, ask } = useUndoableRemove(onRemove);
  const [page, setPage] = useState(1);
  // 不用 key 重挂载：那会把还能撤销的删除立刻提交。
  useResetOnChange([query], () => setPage(1));
  const top = useRef<HTMLDivElement>(null);
  const visible = useMemo(() => items.filter(item => !hidden.has(item.id)), [items, hidden]);
  const groups = useMemo(() => groupsOf(visible), [visible]);
  // 删到最后一页空了，退回仍有内容的那页。
  const current = Math.min(page, Math.max(1, Math.ceil(visible.length / PAGE_SIZE)));
  const shown = useMemo(() => pageOf(groups, current), [groups, current]);
  if (!groups.length) return <Blank title={emptyText} />;
  return <div ref={top} className="jx-memFacts">{shown.map(group => <Section key={group.title} title={group.title || undefined}>
    <ul className="jx-list--boxed">{group.rows.map(item => <FactRow key={item.id} item={item} onRemove={ask} onEdited={onEdited} />)}</ul>
  </Section>)}
    <Pagination size="small" align="end" className="jx-memPager" current={current} pageSize={PAGE_SIZE} total={visible.length}
      onChange={next => { setPage(next); top.current?.scrollIntoView({ block: 'start' }); }} showSizeChanger={false} hideOnSinglePage />
  </div>;
}

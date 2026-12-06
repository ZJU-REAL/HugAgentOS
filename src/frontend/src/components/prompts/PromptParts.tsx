import { useState } from 'react';
import { Button, Input } from 'antd';
import { ArrowDown, ArrowUp, ChevronRight, Pencil, Plus, Power, Trash2, Undo2 } from 'lucide-react';
import { MoreMenu, confirmDanger } from '../ui';
import { t } from '../../i18n';
import type { PromptPart } from './promptTypes';

interface PromptPartsProps {
  parts: PromptPart[];
  onChange: (parts: PromptPart[]) => void;
  /** 读某个片段的默认内容；没有默认内容时返回 null。不支持恢复时不传 */
  loadDefault?: (partId: string) => Promise<string | null>;
}

/** 一个版本的全部片段，直接在正文里改。停用的收在最后。 */
export function PromptParts({ parts, onChange, loadDefault }: PromptPartsProps) {
  const [renaming, setRenaming] = useState<number | null>(null);
  const [showOff, setShowOff] = useState(false);
  const patch = (index: number, change: Partial<PromptPart>) => onChange(parts.map((part, at) => at === index ? { ...part, ...change } : part));
  const ordered = parts.map((part, index) => ({ part, index })).sort((a, b) => a.part.sort_order - b.part.sort_order);
  const on = ordered.filter(item => item.part.is_enabled), off = ordered.filter(item => !item.part.is_enabled);
  const swap = (a: number, b: number) => onChange(parts.map((part, at) => at === a ? { ...part, sort_order: parts[b].sort_order } : at === b ? { ...part, sort_order: parts[a].sort_order } : part));
  const add = () => {
    const order = parts.length ? Math.max(...parts.map(part => part.sort_order)) + 10 : 0;
    onChange([...parts, { part_id: `system/${String(Math.floor(order / 10)).padStart(2, '0')}_custom`, display_name: t('新片段'), content: '', sort_order: order, is_enabled: true }]);
    setRenaming(parts.length);
  };
  const restore = (part: PromptPart, index: number) => confirmDanger({ title: t('恢复“{name}”的默认内容？', { name: part.display_name }), content: t('当前修改将丢失。'), okText: t('恢复'), onOk: async () => {
    const content = await loadDefault!(part.part_id);
    if (content !== null) patch(index, { content });
  } });

  const block = ({ part, index }: { part: PromptPart; index: number }, position: number, list: typeof on) => <section key={index} className={part.is_enabled ? 'jx-revealHost' : 'jx-revealHost is-off'}>
    {renaming === index ? <div className="jx-promptRename">
      <Input autoFocus aria-label={t('名称')} value={part.display_name} onChange={event => patch(index, { display_name: event.target.value })} onPressEnter={() => setRenaming(null)} />
      <Input aria-label="ID" value={part.part_id} onChange={event => patch(index, { part_id: event.target.value })} onPressEnter={() => setRenaming(null)} />
      <Button size="small" onClick={() => setRenaming(null)}>{t('完成')}</Button></div>
      : <header><h2>{part.display_name || part.part_id}</h2><MoreMenu className="jx-reveal" label={t('{name}的操作', { name: part.display_name })} items={[
        { key: 'rename', icon: <Pencil />, label: t('改名称和 ID'), onClick: () => setRenaming(index) },
        ...(loadDefault ? [{ key: 'restore', icon: <Undo2 />, label: t('恢复默认内容'), onClick: () => restore(part, index) }] : []),
        ...(position > 0 ? [{ key: 'up', icon: <ArrowUp />, label: t('上移'), onClick: () => swap(index, list[position - 1].index) }] : []),
        ...(position < list.length - 1 ? [{ key: 'down', icon: <ArrowDown />, label: t('下移'), onClick: () => swap(index, list[position + 1].index) }] : []),
        { key: 'power', icon: <Power />, label: part.is_enabled ? t('停用') : t('启用'), onClick: () => patch(index, { is_enabled: !part.is_enabled }) }, { type: 'divider' },
        { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => { setRenaming(null); onChange(parts.filter((_, at) => at !== index)); } },
      ]} /></header>}
    <Input.TextArea variant="borderless" autoSize={{ minRows: 1 }} aria-label={part.display_name} placeholder={t('写给智能体的要求')} value={part.content} onChange={event => patch(index, { content: event.target.value })} />
  </section>;

  return <div className="jx-promptParts">
    {on.map(block)}
    {off.length > 0 && <button type="button" className="jx-promptOff" aria-expanded={showOff} onClick={() => setShowOff(!showOff)}>{t('{names}，停用', { names: off.map(item => item.part.display_name).join(t('、')) })}<ChevronRight /></button>}
    {showOff && off.map(block)}
    <Button size="small" icon={<Plus />} onClick={add}>{t('添加片段')}</Button>
  </div>;
}

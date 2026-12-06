import { useEffect, useReducer, useState } from 'react';
import type { Editor } from '@tiptap/core';
import { Dropdown, Input, Popover } from 'antd';
import { Bold, ChevronDown, Link, ListChecks, Table2 } from 'lucide-react';
import { t } from '../../../i18n';
import { DockButton, DockGroup } from '../../file/viewer';
import { IconButton } from '../../ui';

/** The few formats people reach for; everything else can be typed as Markdown. */
export function MarkdownFormatControls({ editor }: { editor: Editor }) {
  const [, refresh] = useReducer((count: number) => count + 1, 0);
  useEffect(() => {
    editor.on('transaction', refresh);
    return () => { editor.off('transaction', refresh); };
  }, [editor]);
  const level = ([1, 2, 3] as const).find(value => editor.isActive('heading', { level: value }));
  const run = () => editor.chain().focus();
  return <DockGroup label={t('格式')}>
      <Dropdown trigger={['click']} placement="top" menu={{ items: [
        { key: 'text', label: t('正文'), onClick: () => { run().setParagraph().run(); } },
        ...([1, 2, 3] as const).map(value => ({ key: String(value), label: t('标题 {n}', { n: value }), onClick: () => { run().setHeading({ level: value }).run(); } })),
      ] }}>
        <DockButton>{level ? t('标题 {n}', { n: level }) : t('正文')}<ChevronDown /></DockButton>
      </Dropdown>
      <IconButton label={t('加粗')} icon={<Bold />} active={editor.isActive('bold')} onClick={() => { run().toggleBold().run(); }} />
      <IconButton label={t('待办')} icon={<ListChecks />} active={editor.isActive('taskList')} onClick={() => { run().toggleTaskList().run(); }} />
      <IconButton label={t('插入表格')} icon={<Table2 />} onClick={() => { run().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run(); }} />
      <LinkControl editor={editor} />
  </DockGroup>;
}

function LinkControl({ editor }: { editor: Editor }) {
  const [open, setOpen] = useState(false);
  const active = editor.isActive('link');
  const apply = (href: string) => {
    const chain = editor.chain().focus().extendMarkRange('link');
    if (href.trim()) chain.setLink({ href: href.trim() }).run(); else chain.unsetLink().run();
    setOpen(false);
  };
  return <Popover trigger="click" open={open} onOpenChange={setOpen} destroyOnHidden content={
    <Input autoFocus style={{ width: 260 }} placeholder="https://" aria-label={t('链接地址')}
      defaultValue={String(editor.getAttributes('link').href ?? '')} onPressEnter={event => apply(event.currentTarget.value)} />}>
    <IconButton label={t('链接')} icon={<Link />} active={active} disabled={!active && editor.state.selection.empty} />
  </Popover>;
}

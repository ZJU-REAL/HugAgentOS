import { useState } from 'react';
import { message } from 'antd';
import { Pencil, Trash2 } from 'lucide-react';
import { deleteProfileField, updateProfileField } from '../../api';
import { t } from '../../i18n';
import { Blank, IconButton } from '../ui';
import { InlineEdit } from './InlineEdit';
import { useUndoableRemove } from './useUndoableRemove';
import type { ProfileEntry } from './memoryProfileModel';

/** 「关于你」的每一项，可以单独改或删。 */
export function ProfileView({ entries, onChange }: { entries: ProfileEntry[]; onChange: () => Promise<void> }) {
  const [editing, setEditing] = useState<string>();
  const run = async (action: () => Promise<void>) => {
    try { await action(); await onChange(); }
    catch (exc) { message.error(exc instanceof Error ? exc.message : t('保存失败，请重试')); throw exc; }
  };
  const { hidden, ask } = useUndoableRemove(key => run(() => deleteProfileField(key)));
  if (!entries.length) return <Blank title={t('暂无记忆')} />;
  return <dl className="jx-memProfile">{entries.map((entry, index) => {
    const key = entry.key;
    if (!key) return <div className="jx-memField" key={index}><dt /><dd>{entry.text}</dd></div>;
    if (hidden.has(key)) return null;
    return <div className="jx-memField jx-revealHost" key={key}><dt>{key}</dt>
      {editing === key ? <dd><InlineEdit label={key} value={entry.text} onClose={() => setEditing(undefined)} onSave={text => run(() => updateProfileField(key, text))} /></dd>
        : <><dd>{entry.text}</dd>
          <span className="jx-memRowActions jx-revealSwap">{/* layout-ok: two icon buttons inside one row */}
            <IconButton label={t('编辑')} icon={<Pencil />} onClick={() => setEditing(key)} />
            <IconButton label={t('删除')} icon={<Trash2 />} onClick={() => ask(key)} />
          </span></>}
    </div>;
  })}</dl>;
}

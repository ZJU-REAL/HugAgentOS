import { useState } from 'react';
import { Checkbox, Input, type MenuProps } from 'antd';
import { Download, Folder } from 'lucide-react';
import { t } from '../../i18n';
import { formatListTime } from '../../utils/listTime';
import { formatStorageSize } from '../../utils/storageSize';
import { FileGlyph, IconButton, MoreMenu, Row } from '../ui';
import type { SpaceEntry } from './spaceFilesApi';

/** 在列表里直接写名称：回车或点别处保存，Esc 放弃。 */
export function NameRow({ initial = '', folder, onSave, onCancel }: {
  initial?: string; folder?: boolean; onSave: (name: string) => void; onCancel: () => void;
}) {
  const [name, setName] = useState(initial);
  const value = name.trim();
  const invalid = /[/\\]/.test(value) || value === '.' || value === '..';
  const commit = () => { if (!value || value === initial) onCancel(); else if (!invalid) onSave(value); };
  return <div className="jx-spaceName">
    <Row icon={folder ? <Folder /> : <FileGlyph name={initial} />} title={<Input autoFocus aria-label={t('名称')} value={name}
      status={invalid ? 'error' : undefined} onChange={event => setName(event.target.value)}
      onFocus={event => event.target.setSelectionRange(0, folder ? initial.length : initial.replace(/\.[^.]+$/, '').length)}
      onBlur={() => { if (invalid) onCancel(); else commit(); }} onPressEnter={commit}
      onKeyDown={event => { if (event.key === 'Escape') onCancel(); }} />} />
    {invalid && <span role="alert">{t('名称不能包含 / 或 \\')}</span>}
  </div>;
}

export function SpaceFileRow({ entry, current, checked, bySize, location, menu, onOpen, onCheck, onDownload }: {
  entry: SpaceEntry;
  /** 正在右边打开 */
  current: boolean;
  /** 选择多个时是否勾上；undefined 表示不在选择状态 */
  checked?: boolean;
  bySize: boolean;
  /** 搜索结果所在的下级文件夹 */
  location?: string;
  menu: MenuProps['items'];
  onOpen: () => void;
  onCheck: () => void;
  onDownload: () => void;
}) {
  const selecting = checked !== undefined;
  return <Row title={<span title={entry.name}>{entry.name}</span>} detail={location}
    selected={selecting ? checked : current}
    icon={selecting ? <Checkbox checked={checked} tabIndex={-1} aria-label={t('选择 {name}', { name: entry.name })} />
      : entry.is_directory ? <Folder aria-hidden="true" /> : <FileGlyph name={entry.name} />}
    end={bySize && !entry.is_directory ? formatStorageSize(entry.size) : formatListTime(entry.modified_at)}
    onClick={selecting ? onCheck : onOpen}
    actions={selecting ? undefined : <>
      {!entry.is_directory && <IconButton label={t('下载')} icon={<Download />} onClick={onDownload} />}
      <MoreMenu items={menu} />
    </>} />;
}

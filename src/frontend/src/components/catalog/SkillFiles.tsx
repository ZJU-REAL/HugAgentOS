import { useEffect, useRef, useState } from 'react';
import { Button, Input, message } from 'antd';
import { Trash2 } from 'lucide-react';
import { deleteMySkillFile, getMySkillFile, saveMySkillFile, uploadMySkillFile, type MySkillFileInfo } from '../../api';
import { t } from '../../i18n';
import { formatFileSize } from '../../utils/codeExecUtils';
import { Row, confirmDanger, confirmAction } from '../ui';

/** 后台改全员技能时换成管理接口 */
interface SkillFilesApi {
  read: (skillId: string, name: string) => Promise<{ content: string; is_binary?: boolean }>;
  save: (skillId: string, name: string, content: string) => Promise<unknown>;
  remove: (skillId: string, name: string) => Promise<unknown>;
  upload: (skillId: string, file: File) => Promise<unknown>;
}
const MINE: SkillFilesApi = { read: getMySkillFile, save: saveMySkillFile, remove: deleteMySkillFile, upload: uploadMySkillFile };

interface SkillFilesProps {
  skillId: string;
  files: Array<Pick<MySkillFileInfo, 'filename' | 'size'> & { is_binary?: boolean }>;
  onChanged: () => Promise<void>;
  /** 保存按钮在标题行，由它调用 */
  saveRef: { current: (() => Promise<void>) | null };
  api?: SkillFilesApi;
}

/** 技能文件夹里除说明以外的文件：左边清单，右边直接改。 */
export function SkillFiles({ skillId, files, onChanged, saveRef, api = MINE }: SkillFilesProps) {
  const [current, setCurrent] = useState<{ name: string; binary?: boolean; saved: string | null } | null>(null);
  const [content, setContent] = useState('');
  const [newName, setNewName] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const dirty = !!current && !current.binary && content !== current.saved;

  const save = async () => {
    if (!current || !dirty) return;
    try {
      await api.save(skillId, current.name, content);
      setCurrent({ ...current, saved: content });
      message.success(t('文件已保存'));
      await onChanged();
    } catch (error) { message.error((error as Error).message || t('保存失败')); }
  };
  useEffect(() => { saveRef.current = save; return () => { saveRef.current = null; }; });

  const load = async (file: SkillFilesProps['files'][number]) => {
    if (file.is_binary) { setCurrent({ name: file.filename, binary: true, saved: '' }); return; }
    try {
      const result = await api.read(skillId, file.filename);
      setContent(result.content);
      setCurrent({ name: file.filename, binary: result.is_binary, saved: result.content });
    } catch (error) { message.error((error as Error).message || t('加载文件失败')); }
  };
  const leave = (next: () => void) => {
    if (!dirty) { next(); return; }
    confirmAction({ title: t('{name} 还没保存', { name: current.name }), okText: t('保存'), cancelText: t('不保存'), onOk: () => save().then(next), onCancel: next });
  };
  const create = () => {
    const name = (newName || '').trim();
    if (!name) { setNewName(null); return; }
    if (name === 'SKILL.md') { message.warning(t('SKILL.md 在“说明”里改')); return; }
    if (files.some(file => file.filename === name)) { message.warning(t('已存在同名文件')); return; }
    setNewName(null);
    leave(() => { setCurrent({ name, saved: null }); setContent(''); });
  };
  const remove = (name: string) => confirmDanger({
    title: t('删除 {name}？', { name }), content: t('此操作不可恢复。'),
    onOk: async () => {
      try { await api.remove(skillId, name); if (current?.name === name) setCurrent(null); await onChanged(); }
      catch (error) { message.error((error as Error).message || t('删除失败')); }
    },
  });
  const upload = async (list: FileList | null) => {
    for (const file of Array.from(list || [])) {
      try { await api.upload(skillId, file); } catch (error) { message.error((error as Error).message || t('上传失败')); }
    }
    await onChanged();
  };

  return <div className="jx-skillFiles">
    <div>
      {files.map(file => <Row key={file.filename} title={file.filename} end={formatFileSize(file.size)} selected={file.filename === current?.name} onClick={() => leave(() => void load(file))}
        actions={<Button type="text" size="small" shape="circle" aria-label={t('删除 {name}', { name: file.filename })} icon={<Trash2 />} onClick={() => remove(file.filename)} />} />)}
      {newName === null ? <footer>
        <Button type="text" size="small" onClick={() => setNewName('')}>{t('新建')}</Button>
        <Button type="text" size="small" onClick={() => inputRef.current?.click()}>{t('上传')}</Button>
      </footer> : <Input size="small" autoFocus aria-label={t('文件名')} placeholder="scripts/run.py" value={newName} onChange={event => setNewName(event.target.value)} onPressEnter={create} onBlur={create} />}
      <input ref={inputRef} type="file" multiple hidden onChange={event => { void upload(event.target.files); event.target.value = ''; }} />
    </div>
    {current && (current.binary ? <p>{t('这个文件不能在这里改，删掉后重新上传')}</p>
      : <Input.TextArea aria-label={current.name} variant="filled" spellCheck={false} value={content} onChange={event => setContent(event.target.value)} />)}
  </div>;
}

import { useEffect, useState } from 'react';
import { Button, Input, message } from 'antd';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectDetail } from '../../types';
import { Blank } from '../ui';
import { t } from '../../i18n';

const MAX_BYTES = 32768;

function InstructionsEditor({ project, onClose }: { project: ProjectDetail; onClose: () => void }) {
  const updateInstructions = useProjectStore(s => s.updateInstructions);
  const [text, setText] = useState(project.instructions || '');
  // 以打开时的版本为准，保存时后端据此发现别人同时改过。
  const [revision] = useState(project.instructions_revision);
  const [saving, setSaving] = useState(false);
  const over = new TextEncoder().encode(text).length - MAX_BYTES;
  const save = async () => {
    setSaving(true);
    try { await updateInstructions(text, revision); message.success(t('已保存')); onClose(); }
    catch (error) { message.error((error as Error)?.message || t('保存失败')); setSaving(false); }
  };
  return <div className="jx-projectInstructions">
    <Input.TextArea autoFocus aria-label={t('项目指令')} value={text} status={over > 0 ? 'error' : undefined} onChange={event => setText(event.target.value)}
      placeholder={t('为本项目的对话设定基调、目标、必须遵守的规则等…')} />
    <footer>
      {over > 0 && <span className="is-error" role="alert">{t('超出 {n} 字节', { n: over })}</span>}
      <Button type="text" disabled={saving} onClick={onClose}>{t('取消')}</Button>
      <Button type="primary" loading={saving} disabled={over > 0} onClick={() => void save()}>{t('保存')}</Button>
    </footer>
  </div>;
}

const SYNC_MS = 10_000;

/** 项目指令，和项目根目录的 AGENTS.md 是同一份内容。 */
export default function ProjectInstructionsPane({ project }: { project: ProjectDetail }) {
  const editing = useProjectStore(s => s.instructionsEditOpen);
  const setEditing = useProjectStore(s => s.setInstructionsEditOpen);
  const refresh = useProjectStore(s => s.refreshInstructions);
  const [syncError, setSyncError] = useState('');
  const projectId = project.project_id;
  useEffect(() => {
    let disposed = false;
    let refreshing = false;
    let syncedAt = Date.now();
    const sync = async () => {
      if (document.hidden || refreshing) return;
      refreshing = true;
      syncedAt = Date.now();
      try { await refresh(); if (!disposed) setSyncError(''); }
      catch (error) { if (!disposed) setSyncError((error as Error).message || t('加载失败')); }
      finally { refreshing = false; }
    };
    const timer = window.setInterval(() => void sync(), SYNC_MS);
    // Hidden tabs skip the timer, so a tab shown again catches up at once; an alt-tab (focus) does not.
    const onVisible = () => { if (Date.now() - syncedAt >= SYNC_MS) void sync(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => { disposed = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible); };
  }, [projectId, refresh]);
  const edit = async () => {
    try { await refresh(); setSyncError(''); setEditing(true); }
    catch (error) { setSyncError((error as Error).message || t('加载失败')); }
  };
  const canEdit = project.permission === 'admin' || project.permission === 'edit';
  if (editing && canEdit) return <InstructionsEditor project={project} onClose={() => setEditing(false)} />;
  return <div className="jx-projectInstructions">
    {syncError && <Blank error title={syncError} onRetry={() => void edit()} />}
    {project.instructions ? <pre>{project.instructions}</pre>
      : <Blank title={t('暂无指令')} detail={t('与项目根目录 AGENTS.md 同步，可输入 /init 自动生成')} action={canEdit && <Button onClick={() => void edit()}>{t('添加指令')}</Button>} />}
    {canEdit && project.instructions && <footer><Button title={t('与项目根目录 AGENTS.md 同步，可输入 /init 自动生成')} onClick={() => void edit()}>{t('编辑')}</Button></footer>}
  </div>;
}

import { useEffect, useState } from 'react';
import { Button, message } from 'antd';
import { defaultProjectEnvironment, getProjectEnvironment, saveProjectEnvironment, type ProjectEnvironment } from '../../api/projectEnvironment';
import { SkeletonLines } from '../common/LoadState';
import { Blank } from '../ui';
import ProjectEnvironmentEditor from './ProjectEnvironmentEditor';
import { t } from '../../i18n';

/** 这个项目的对话能用哪些智能体、技能、连接器和插件；保存后从下一轮对话生效。 */
export default function ProjectAbilityPane({ projectId, canEdit = true, onSaved }: { projectId: string; canEdit?: boolean; onSaved?: () => void }) {
  const [saved, setSaved] = useState<ProjectEnvironment | null>(null);
  const [config, setConfig] = useState(defaultProjectEnvironment);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [ready, setReady] = useState(false);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    let active = true;
    setSaved(null);
    setError('');
    getProjectEnvironment(projectId).then(detail => { if (active) { setSaved(detail.config); setConfig(detail.config); } },
      failure => { if (active) setError(failure.message || t('加载失败')); });
    return () => { active = false; };
  }, [projectId, attempt]);
  if (error) return <Blank error title={t('当前设置加载失败')} detail={error} onRetry={() => setAttempt(value => value + 1)} />;
  if (!saved) return <SkeletonLines rows={6} />;
  const save = async () => {
    setSaving(true);
    try {
      const { config: next } = await saveProjectEnvironment(projectId, config);
      setSaved(next);
      setConfig(next);
      message.success(t('项目环境已更新，从下一轮对话生效'));
      onSaved?.();
    } catch (failure) { message.error((failure as Error).message || t('保存项目环境失败')); } finally { setSaving(false); }
  };
  const changed = JSON.stringify(saved) !== JSON.stringify(config);
  return <div className="jx-projectAbility">
    <ProjectEnvironmentEditor value={config} onChange={setConfig} projectId={projectId} onReadyChange={setReady} disabled={!canEdit} />
    {changed && <footer>
      <Button type="text" disabled={saving} onClick={() => setConfig(saved)}>{t('取消')}</Button>
      <Button type="primary" loading={saving} disabled={!ready} onClick={() => void save()}>{t('保存')}</Button>
    </footer>}
  </div>;
}

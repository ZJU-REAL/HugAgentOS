import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button, Popover, Switch, Tooltip, message } from 'antd';
import { EllipsisVertical } from 'lucide-react';
import { deleteMemory, getMemories } from '../../api';
import { useProjectStore } from '../../stores/projectStore';
import type { MemoryItem, ProjectDetail } from '../../types';
import { SkeletonLines } from '../common/LoadState';
import { FactsList } from '../memory/FactsList';
import { Blank, IconButton, SearchAction } from '../ui';
import { t } from '../../i18n';

export default function ProjectMemoryPane({ project }: { project: ProjectDetail }) {
  const updateProject = useProjectStore(s => s.updateProject);
  const [items, setItems] = useState<MemoryItem[] | null>(null);
  const [serviceOn, setServiceOn] = useState(true);
  const [error, setError] = useState('');
  const [keyword, setKeyword] = useState('');
  const [saving, setSaving] = useState('');
  const { project_id: projectId, memory_enabled: reading, memory_write_enabled: writing } = project;
  const canEdit = project.permission === 'admin' || project.permission === 'edit';
  const reload = useCallback(async () => {
    setError('');
    try {
      const data = await getMemories(projectId);
      setServiceOn(data.enabled);
      setItems(data.items || []);
    } catch (failure) { setError((failure as Error)?.message || t('加载项目记忆失败')); }
  }, [projectId]);
  useEffect(() => { if (reading) void reload(); }, [reload, reading]);
  const change = async (patch: { memory_enabled?: boolean; memory_write_enabled?: boolean }) => {
    setSaving(Object.keys(patch)[0]);
    try { await updateProject(patch); } catch (failure) { message.error((failure as Error)?.message || t('保存失败')); } finally { setSaving(''); }
  };
  const remove = useCallback(async (id: string) => {
    try { await deleteMemory(id); setItems(current => current && current.filter(item => item.id !== id)); }
    catch (failure) { message.error((failure as Error)?.message || t('删除失败')); throw failure; }
  }, []);
  const word = keyword.trim().toLowerCase();
  const shown = useMemo(() => (items || []).filter(item => !word || (item.memory + (item.applies_to || '')).toLowerCase().includes(word)), [items, word]);
  const toggles = <Tooltip title={canEdit ? '' : t('仅项目编辑者可修改')}><div className="jx-projectMemory-switches">
    <label>{t('在对话中使用')}<Switch size="small" checked={reading} disabled={!canEdit} loading={saving === 'memory_enabled'} onChange={on => void change({ memory_enabled: on })} /></label>
    <label>{t('自动记录新记忆')}<Switch size="small" checked={writing} disabled={!canEdit} loading={saving === 'memory_write_enabled'} onChange={on => void change({ memory_write_enabled: on })} /></label>
  </div></Tooltip>;
  let body = <FactsList query={word} items={shown} onRemove={remove} onEdited={() => void reload()} emptyText={word ? t('未找到相关记忆') : t('暂无项目记忆')} />;
  if (!reading) body = <Blank title={t('项目记忆已关闭')} action={canEdit && <Button loading={!!saving} onClick={() => void change({ memory_enabled: true })}>{t('打开')}</Button>} />;
  else if (error) body = <Blank error title={t('记忆加载失败')} detail={error} onRetry={() => void reload()} />;
  else if (!items) body = <SkeletonLines rows={4} />;
  else if (!serviceOn) body = <Blank title={t('记忆服务未开启，请联系管理员')} />;
  return <>
    <div className="jx-projectRail-tools">
      <span>{reading && items?.length ? t('{n} 条', { n: items.length }) : ''}</span>
      {reading && !!items?.length && <SearchAction value={keyword} onChange={setKeyword} placeholder={t('搜索记忆')} />}
      <Popover trigger="click" placement="bottomRight" arrow={false} content={toggles}><IconButton label={t('项目记忆设置')} icon={<EllipsisVertical />} /></Popover>
    </div>
    {body}
  </>;
}

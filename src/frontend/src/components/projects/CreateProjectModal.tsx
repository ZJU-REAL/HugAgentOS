import { useEffect, useMemo, useState } from 'react';
import { Button, Form, Input, Modal, Segmented, TreeSelect } from 'antd';
import { defaultProjectEnvironment } from '../../api/projectEnvironment';
import { createProjectIn, loadProjectFolders, ProjectTeamSelect, type ProjectFolderNode } from '../../projectEdition';
import { projectCreationTargets, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useProjectStore } from '../../stores/projectStore';
import ProjectEnvironmentEditor from './ProjectEnvironmentEditor';
import { t } from '../../i18n';

interface TreeNode { value: string; title: string; children?: TreeNode[] }
const toTree = (nodes: ProjectFolderNode[]): TreeNode[] => nodes.map(node =>
  ({ value: node.folder_id, title: node.name, children: node.children?.length ? toTree(node.children) : undefined }));

function CreateProjectForm({ initialName, onCreated, onCancel }: { initialName: string; onCreated: (id: string) => void; onCancel: () => void }) {
  const [name, setName] = useState(initialName);
  const [goal, setGoal] = useState('');
  const [teamId, setTeamId] = useState<string>();
  const [folderId, setFolderId] = useState<string>();
  const [loaded, setLoaded] = useState<{ teamId?: string; folders: ProjectFolderNode[] }>({ folders: [] });
  const [environment, setEnvironment] = useState(defaultProjectEnvironment);
  const [ready, setReady] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    loadProjectFolders(teamId).then(folders => { if (active) setLoaded({ teamId, folders }); }, () => {});
    return () => { active = false; };
  }, [teamId]);
  // 换归属后，旧归属的文件夹不再显示
  const folders = loaded.teamId === teamId ? loaded.folders : null;
  const tree = useMemo(() => toTree(folders || []), [folders]);
  const submit = async () => {
    if (!name.trim() || !ready || busy) return;
    setBusy(true);
    setError('');
    try { onCreated(await createProjectIn(teamId, name.trim(), goal.trim() || undefined, folderId, environment)); }
    catch (failure) { setError((failure as Error)?.message || t('创建失败')); setBusy(false); }
  };
  return <Form layout="vertical" className="jx-createProject" onFinish={() => void submit()}>
    <Form.Item label={t('项目名称')} required>
      <Input autoFocus aria-label={t('项目名称')} value={name} maxLength={120} onChange={event => setName(event.target.value)} />
    </Form.Item>
    <Form.Item label={t('项目目标')}>
      <Input.TextArea aria-label={t('项目目标')} value={goal} maxLength={2000} autoSize={{ minRows: 2, maxRows: 6 }} onChange={event => setGoal(event.target.value)} />
    </Form.Item>
    <ProjectTeamSelect value={teamId} onChange={next => { setTeamId(next); setFolderId(undefined); }} />
    <Form.Item label={t('文件夹')}>
      <TreeSelect value={folderId} onChange={setFolderId} treeData={tree} allowClear showSearch treeNodeFilterProp="title"
        placeholder={t('新建同名文件夹')} popupMatchSelectWidth />
    </Form.Item>
    <Form.Item label={t('可用能力')}>
      <Segmented<'all' | 'custom'> value={environment.mode} onChange={mode => setEnvironment(current => ({ ...current, mode }))}
        options={[{ value: 'all', label: t('全部能力') }, { value: 'custom', label: t('手动选择') }]} />
    </Form.Item>
    {environment.mode === 'custom' && <ProjectEnvironmentEditor value={environment} onChange={setEnvironment} onReadyChange={setReady} hideMode />}
    {error && <div className="jx-createProject-error" role="alert">{error}</div>}
    <div className="jx-createProject-actions">
      <Button type="text" onClick={onCancel} disabled={busy}>{t('取消')}</Button>
      <Button type="primary" htmlType="submit" loading={busy} disabled={!name.trim() || !ready}>{t('创建')}</Button>
    </div>
  </Form>;
}

/** 新建项目弹窗：列表页、侧栏和输入框的项目菜单共用。不传 open 时跟随 projectStore.createModalOpen。 */
export default function CreateProjectModal({ open: openProp, onOpenChange, onCreated, initialName = '' }: {
  open?: boolean; onOpenChange?: (open: boolean) => void; onCreated?: (projectId: string) => void; initialName?: string;
}) {
  const storeOpen = useProjectStore(s => s.createModalOpen);
  const setStoreOpen = useProjectStore(s => s.setCreateModalOpen);
  const isDesktop = useDeploymentModeStore(s => s.isDesktop);
  const provisionMode = useDeploymentModeStore(s => s.provisionMode);
  const setOpen = onOpenChange ?? setStoreOpen;
  if (!projectCreationTargets(isDesktop, provisionMode).cloud) return null;
  return <Modal open={openProp ?? storeOpen} title={t('新建项目')} footer={null} width={560} centered destroyOnHidden onCancel={() => setOpen(false)}>
    <CreateProjectForm initialName={initialName} onCancel={() => setOpen(false)} onCreated={id => { setOpen(false); onCreated?.(id); }} />
  </Modal>;
}

import { useState, type ReactNode } from 'react';
import { Dropdown } from 'antd';
import { ChevronDown, Cloud, Folder, FolderOpen, Laptop, LoaderCircle, Lock, MessageCircle, Plus, Unplug } from 'lucide-react';
import { isLocalChat, isLocalProject, isRegisteredLocalChat } from '../../api';
import { useChatStore } from '../../stores';
import { useProjectStore } from '../../stores/projectStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { localPlaneBlocked, pickLocalFolder, useLocalPlane } from '../desktop/hybrid/localPlane';
import CreateProjectModal from '../projects/CreateProjectModal';
import { t } from '../../i18n';
import { Menu, MenuDivider, MenuItem, MenuSearch } from './menu';
import type { ComposerState } from './useComposerState';

const GROUP_LIMIT = 5;

function GroupHead({ icon, label }: { icon: ReactNode; label: string }) {
  return <div className="jx-menuGroup jx-menuGroup--icon" role="presentation">{icon}{label}</div>;
}

/**
 * 输入框上层的项目位：新对话放进哪个项目。
 *
 * 桌面双模式下位置跟着选择走：菜单分「云端」「本机」两组，选了哪一组里的一项，对话就在
 * 哪一侧运行；没放进项目时是「云端对话 / 本机对话」。开聊之后绑定的项目不能再换
 * （会话已经落在某一侧，中途搬家会割裂历史）。
 */
export function ComposerProjectMenu({ state }: { state: ComposerState }) {
  const { currentChatId, boundProjectId, boundProjectName, projects, projectOpen, setProjectOpen } = state;
  const dual = useDeploymentModeStore((s) => s.provisionMode) === 'dual';
  // 与输入框、对话区同一个判断：本机启动中/连不上时本机组整组不可选。
  const plane = useLocalPlane();
  const setChatRunTarget = useChatStore((s) => s.setChatRunTarget);
  const [query, setQuery] = useState('');
  const started = !!state.chatSummary && (state.chatSummary.messageCount > 0 || isRegisteredLocalChat(currentChatId));
  const local = boundProjectId ? isLocalProject(boundProjectId) : isLocalChat(currentChatId);

  const close = () => setProjectOpen(false);
  const pickPlain = (wantLocal: boolean) => {
    close();
    if (boundProjectId) state.unbindChatProject(currentChatId);
    if (dual) setChatRunTarget(currentChatId, wantLocal ? 'local' : undefined);
  };
  const pickProject = (projectId: string, projectName: string) => { close(); state.onPickProject(projectId, projectName); };
  const createCloud = () => { close(); state.setProjectCreateModalOpen(true); };
  const openFolder = () => { close(); pickLocalFolder(); };

  const needle = query.trim().toLowerCase();
  const matches = projects.filter((p) => !needle || p.name.toLowerCase().includes(needle));
  const canCreateCloud = !state.isDesktopShell || state.canCreateCloudProject;
  const canOpenFolder = state.isDesktopShell && state.canCreateLocalProject;
  const name = boundProjectId ? boundProjectName : dual ? (local ? t('本机对话') : t('云端对话')) : t('默认');
  const icon = local ? <Laptop /> : boundProjectId || !dual ? <Folder /> : <Cloud />;
  const projectRow = (p: typeof projects[number], disabled = false) => <MenuItem key={p.project_id} label={p.name} title={p.name}
    checked={p.project_id === boundProjectId} disabled={disabled}
    icon={p.kind === 'local' ? <Laptop /> : <Folder />} onClick={() => pickProject(p.project_id, p.name)} />;

  // 开聊后位置锁定：绑定的项目不能换；双模式下没放进项目的对话也不能在云端/本机之间换（请求已落在一侧）。
  if (started && (boundProjectId || dual)) {
    return <span className="jx-composerCtx-item" title={t('对话开始后不可更改')}>{icon}<span>{name}</span><Lock className="jx-chevron" /></span>;
  }

  let body: ReactNode;
  if (dual) {
    // 不搜索时每组只列最近几个（列表已按活跃度排好），本机组不会被一长串云端项目挤出视野；其余靠搜索。
    const group = (local: boolean) => {
      const rows = matches.filter((p) => (p.kind === 'local') === local);
      return needle ? rows : rows.filter((p, i) => i < GROUP_LIMIT || p.project_id === boundProjectId);
    };
    const cloudRows = group(false);
    const localRows = group(true);
    const waiting = localPlaneBlocked(plane);
    body = <div className="jx-menuScroll">
      {(!needle || cloudRows.length > 0) && <GroupHead icon={<Cloud />} label={t('云端')} />}
      {!needle && <MenuItem label={t('云端对话')} icon={<MessageCircle />} checked={!boundProjectId && !local} onClick={() => pickPlain(false)} />}
      {cloudRows.map((p) => projectRow(p))}
      {!needle && canCreateCloud && <MenuItem label={t('新建云端项目')} icon={<Plus />} onClick={createCloud} />}
      {!needle && <MenuDivider />}
      {(!needle || localRows.length > 0) && <GroupHead icon={<Laptop />} label={t('本机')} />}
      {!needle && waiting && <MenuItem label={plane === 'offline' ? t('连不上本机服务') : t('本机服务正在启动')}
        icon={plane === 'offline' ? <Unplug /> : <LoaderCircle className="jx-spin" />} disabled onClick={() => undefined} />}
      {!needle && <MenuItem label={t('本机对话')} icon={<MessageCircle />} checked={!boundProjectId && local} disabled={waiting} onClick={() => pickPlain(true)} />}
      {localRows.map((p) => projectRow(p, waiting))}
      {!needle && !waiting && canOpenFolder && <MenuItem label={t('打开本机文件夹')} icon={<FolderOpen />} onClick={openFolder} />}
      {needle && matches.length === 0 && <div className="jx-menuEmpty">{t('无匹配结果')}</div>}
    </div>;
  } else {
    body = <>
      <div className="jx-menuScroll">
        {!needle && <MenuItem label={t('不放进项目')} icon={<MessageCircle />} checked={!boundProjectId} onClick={() => pickPlain(false)} />}
        {matches.map((p) => projectRow(p))}
        {needle && matches.length === 0 && <div className="jx-menuEmpty">{t('无匹配结果')}</div>}
      </div>
      {(canCreateCloud || canOpenFolder) && <MenuDivider />}
      {canCreateCloud && <MenuItem label={t('新建项目')} icon={<Plus />} onClick={createCloud} />}
      {canOpenFolder && <MenuItem label={t('打开文件夹')} icon={<FolderOpen />} onClick={openFolder} />}
    </>;
  }

  return <>
    <Dropdown trigger={['click']} placement="topLeft" destroyOnHidden open={projectOpen}
      onOpenChange={(open) => {
        setProjectOpen(open);
        setQuery('');
        if (open && projects.length === 0) void state.fetchProjects();
      }}
      popupRender={() => <Menu label={t('项目')} className="jx-projectMenu">
        <MenuSearch value={query} onChange={setQuery} placeholder={t('搜索项目')} autoFocus />
        {body}
      </Menu>}>
      <button type="button" className="jx-composerCtx-item is-link" aria-haspopup="menu" aria-expanded={projectOpen}
        aria-label={boundProjectId ? t('本对话属于项目「{name}」，点击切换', { name }) : t('选择项目')}>
        {icon}<span>{name}</span><ChevronDown className="jx-chevron" />
      </button>
    </Dropdown>
    <CreateProjectModal onCreated={(projectId) => {
      const created = useProjectStore.getState().list.find((p) => p.project_id === projectId);
      state.bindChatProject(currentChatId, projectId, created?.name || t('项目'));
    }} />
  </>;
}

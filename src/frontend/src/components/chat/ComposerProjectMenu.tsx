import { useState, type ReactNode } from 'react';
import { Dropdown } from 'antd';
import { ChevronDown, Folder, FolderOpen, Laptop, MessageCircle, Plus, Cloud, LoaderCircle, Lock, Unplug } from 'lucide-react';
import { isLocalChat, isLocalProject, isRegisteredLocalChat } from '../../api';
import { useChatStore } from '../../stores';
import { useProjectStore } from '../../stores/projectStore';
import { useHybridDualMode } from '../../stores/deploymentModeStore';
import { localPlaneBlocked, pickLocalFolder, useLocalPlane, type LocalPlane } from '../desktop/hybrid/localPlane';
import CreateProjectModal from '../projects/CreateProjectModal';
import { isTeamProject, projectKindIcon } from '../projects/projectKindIcon';
import { t } from '../../i18n';
import { Menu, MenuDivider, MenuGroup, MenuItem, MenuSearch } from './menu';
import { ThisComputerIcon } from '../desktop/hybrid/ThisComputerIcon';
import type { ComposerState } from './useComposerState';

const GROUP_LIMIT = 5;

type ProjectRow = ComposerState['projects'][number];
// 双模式下按位置给图标（本机文件夹 / 云端 / 团队），其它形态沿用原来的本机笔记本 / 文件夹。
const rowIcon = (kind: string | undefined) => projectKindIcon(kind, kind === 'local' ? Laptop : Folder);

/**
 * 输入框上层的项目位：新对话放进哪个项目。
 *
 * 桌面双模式下分两段：左段选位置（本机 / 云端），右段只列这个位置的项目；换位置时项目回到
 * 那一侧的「本机对话 / 云端对话」。开聊之后两段都锁定（会话已经落在某一侧，中途搬家会割裂历史）。
 */
export function ComposerProjectMenu({ state }: { state: ComposerState }) {
  const { currentChatId, boundProjectId, boundProjectName, projects, projectOpen, setProjectOpen } = state;
  const dual = useHybridDualMode();
  // 与输入框、对话区同一个判断：本机启动中/连不上时本机一侧不可选。
  const plane = useLocalPlane();
  const setChatRunTarget = useChatStore((s) => s.setChatRunTarget);
  const [query, setQuery] = useState('');
  const started = !!state.chatSummary && (state.chatSummary.messageCount > 0 || isRegisteredLocalChat(currentChatId));
  const local = boundProjectId ? isLocalProject(boundProjectId) : isLocalChat(currentChatId);
  const waiting = localPlaneBlocked(plane);

  const close = () => setProjectOpen(false);
  const pickPlain = (wantLocal: boolean) => {
    close();
    if (boundProjectId) state.unbindChatProject(currentChatId);
    if (dual) setChatRunTarget(currentChatId, wantLocal ? 'local' : undefined);
  };
  const pickProject = (projectId: string, projectName: string) => { close(); state.onPickProject(projectId, projectName); };
  const createCloud = () => { close(); state.setProjectCreateModalOpen(true); };
  const openFolder = () => { close(); pickLocalFolder(); };

  const canCreateCloud = !state.isDesktopShell || state.canCreateCloudProject;
  const canOpenFolder = state.isDesktopShell && state.canCreateLocalProject;
  const name = boundProjectId ? boundProjectName : dual ? (local ? t('本机对话') : t('云端对话')) : t('默认');
  // 双模式里没放进项目是对话气泡。
  const icon = dual && !boundProjectId ? <MessageCircle />
    : rowIcon(local ? 'local' : projects.find((p) => p.project_id === boundProjectId)?.kind);
  const location = dual && <ComposerLocationMenu local={local} plane={plane} waiting={waiting} locked={started} onPick={pickPlain} />;

  // 开聊后位置锁定：绑定的项目不能换；双模式下没放进项目的对话也不能在云端/本机之间换（请求已落在一侧）。
  if (started && (boundProjectId || dual)) return <>{location}<LockedCtxItem icon={icon} name={name} /></>;

  const needle = query.trim().toLowerCase();
  const matches = projects.filter((p) => !needle || p.name.toLowerCase().includes(needle));
  const empty = needle && <div className="jx-menuEmpty">{t('无匹配结果')}</div>;
  const projectRow = (p: ProjectRow, disabled = false) => <MenuItem key={p.project_id} label={p.name} title={p.name}
    checked={p.project_id === boundProjectId} disabled={disabled} icon={rowIcon(p.kind)}
    onClick={() => pickProject(p.project_id, p.name)} />;

  let body: ReactNode;
  if (dual) {
    // 不搜索时每组只列最近几个（列表已按活跃度排好），其余靠搜索。
    const limit = (rows: ProjectRow[]) => needle ? rows : rows.filter((p, i) => i < GROUP_LIMIT || p.project_id === boundProjectId);
    if (local) {
      const rows = limit(matches.filter((p) => p.kind === 'local'));
      body = <>
        <div className="jx-menuScroll">
          {!needle && waiting && <LocalPlaneWaitingItem plane={plane} />}
          {!needle && <MenuItem label={t('本机对话')} icon={<MessageCircle />} checked={!boundProjectId} disabled={waiting} onClick={() => pickPlain(true)} />}
          {rows.map((p) => projectRow(p, waiting))}
          {rows.length === 0 && empty}
        </div>
        {!needle && !waiting && canOpenFolder && <><MenuDivider /><MenuItem label={t('打开本机文件夹')} icon={<FolderOpen />} onClick={openFolder} /></>}
      </>;
    } else {
      const cloud = matches.filter((p) => p.kind !== 'local');
      const mine = limit(cloud.filter((p) => !isTeamProject(p.kind)));
      const team = limit(cloud.filter((p) => isTeamProject(p.kind)));
      body = <>
        <div className="jx-menuScroll">
          {!needle && <MenuItem label={t('云端对话')} icon={<MessageCircle />} checked={!boundProjectId} onClick={() => pickPlain(false)} />}
          {mine.length > 0 && <MenuGroup>{t('我的项目')}</MenuGroup>}
          {mine.map((p) => projectRow(p))}
          {team.length > 0 && <MenuGroup>{t('团队项目')}</MenuGroup>}
          {team.map((p) => projectRow(p))}
          {mine.length + team.length === 0 && empty}
        </div>
        {!needle && canCreateCloud && <><MenuDivider /><MenuItem label={t('新建云端项目')} icon={<Plus />} onClick={createCloud} /></>}
      </>;
    }
  } else {
    body = <>
      <div className="jx-menuScroll">
        {!needle && <MenuItem label={t('默认')} icon={<MessageCircle />} checked={!boundProjectId} onClick={() => pickPlain(false)} />}
        {matches.map((p) => projectRow(p))}
        {matches.length === 0 && empty}
      </div>
      {(canCreateCloud || canOpenFolder) && <MenuDivider />}
      {canCreateCloud && <MenuItem label={t('新建项目')} icon={<Plus />} onClick={createCloud} />}
      {canOpenFolder && <MenuItem label={t('打开文件夹')} icon={<FolderOpen />} onClick={openFolder} />}
    </>;
  }

  return <>
    {location}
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

function LockedCtxItem({ icon, name }: { icon: ReactNode; name: ReactNode }) {
  return <span className="jx-composerCtx-item" title={t('对话开始后不可更改')}>{icon}<span>{name}</span><Lock className="jx-chevron" /></span>;
}

/** 本机服务启动中 / 连不上时，本机一侧那一行（不可选）。 */
function LocalPlaneWaitingItem({ plane, checked }: { plane: LocalPlane; checked?: boolean }) {
  return <MenuItem label={plane === 'offline' ? t('连不上本机服务') : t('本机服务正在启动')} checked={checked}
    icon={plane === 'offline' ? <Unplug /> : <LoaderCircle className="jx-spin" />} disabled onClick={() => undefined} />;
}

/**
 * 桌面双模式输入框上层的左段：对话在哪里运行（这台电脑 / 云端）。
 * 换位置时右段的项目回到那一侧的「本机对话 / 云端对话」，由调用方处理；开聊后锁定。
 */
function ComposerLocationMenu({ local, plane, waiting, locked, onPick }: {
  local: boolean; plane: LocalPlane; waiting: boolean; locked: boolean; onPick: (wantLocal: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const icon = local ? <ThisComputerIcon /> : <Cloud />;
  // 壳目前没有给出电脑名，统一写「本机」。
  const name = local ? t('本机') : t('云端');
  if (locked) return <LockedCtxItem icon={icon} name={name} />;
  const pick = (wantLocal: boolean) => { setOpen(false); if (wantLocal !== local) onPick(wantLocal); };
  return <Dropdown trigger={['click']} placement="topLeft" destroyOnHidden open={open} onOpenChange={setOpen}
    popupRender={() => <Menu label={t('选择位置')} className="jx-locationMenu">
      {waiting
        ? <LocalPlaneWaitingItem plane={plane} checked={local} />
        : <MenuItem label={t('本机')} icon={<ThisComputerIcon />} checked={local} onClick={() => pick(true)} />}
      <MenuItem label={t('云端')} icon={<Cloud />} checked={!local} onClick={() => pick(false)} />
    </Menu>}>
    <button type="button" className="jx-composerCtx-item is-link" aria-haspopup="menu" aria-expanded={open}
      aria-label={t('选择位置')}>
      {icon}<span>{name}</span><ChevronDown className="jx-chevron" />
    </button>
  </Dropdown>;
}

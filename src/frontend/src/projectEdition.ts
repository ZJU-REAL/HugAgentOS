import type { ReactNode } from 'react';
import type { MenuProps } from 'antd';
import { listPersonalFolderTree, listProjectChats } from './api';
import type { ProjectEnvironment } from './api/projectEnvironment';
import { useProjectStore } from './stores/projectStore';
import type { ChatItem, ProjectItem } from './types';
import { t } from './i18n';

/** 社区版只有个人项目和本机项目。 */
export interface ProjectFolderNode { folder_id: string; name: string; children?: ProjectFolderNode[] }
export type ConversationScope = 'all' | 'mine' | 'shared';

export const projectSource = (project: ProjectItem): string => project.kind === 'local' ? t('本机') : t('个人');
export const loadProjectFolders = (_scope?: string): Promise<ProjectFolderNode[]> => listPersonalFolderTree();
export const createProjectIn = (_scope: string | undefined, name: string, description?: string, folderId?: string, environment?: ProjectEnvironment) =>
  useProjectStore.getState().createPersonal(name, description, folderId, environment);
export function useProjectTeamMenu(_project: ProjectItem | null): { items: NonNullable<MenuProps['items']>; dialog: ReactNode } {
  return { items: [], dialog: null };
}
export const fetchProjectChats = (projectId: string, _scope: ConversationScope) => listProjectChats(projectId, 1, 50);
export function ConversationScopeFilter(_props: { project: ProjectItem; value: ConversationScope; onChange: (scope: ConversationScope) => void }) { return null; }
export const conversationNote = (_project: ProjectItem, _chat: ChatItem): string => '';
export const conversationSharingItems = (_project: ProjectItem, _chat: ChatItem): NonNullable<MenuProps['items']> => [];
export function ProjectTeamSelect(_props: { value?: string; onChange: (scope?: string) => void }) { return null; }

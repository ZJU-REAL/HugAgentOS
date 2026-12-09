import { message } from 'antd';
import { confirmDanger } from '../ui';
import { useAutomationChatStore } from '../../stores/automationChatStore';
import { useChatStore } from '../../stores/chatStore';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectItem } from '../../types';
import { t } from '../../i18n';

export function confirmDeleteProject(project: ProjectItem, onDeleted?: () => void) {
  confirmDanger({
    title: t('删除“{name}”？', { name: project.name }),
    content: t('直接上传的文件将一并删除，引用的文件不受影响。如需恢复，请联系管理员。'),
    onOk: async () => {
      try {
        await useProjectStore.getState().deleteProject(project.project_id);
        onDeleted?.();
      } catch (error) { message.error((error as Error)?.message || t('删除失败')); throw error; }
    },
  });
}

export function startProjectChat(project: ProjectItem) {
  useChatStore.getState().newChat({ projectId: project.project_id, projectName: project.name });
  useChatStore.getState().setToolResultPanel(null);
  useAutomationChatStore.getState().exitAutomationChat();
}

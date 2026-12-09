import { message } from 'antd';
import {
  getProject, getSession, isHybridDual, isLocalProject, openLocalSiteEditor, prepareLocalSiteProject, type SiteItem,
} from '../../api';
import { t } from '../../i18n';
import { useCatalogStore } from '../../stores';
import { useChatStore } from '../../stores/chatStore';
import { composerActions, readComposer, useComposerStore } from '../../stores/composerStore';
import { pickSiteEditChat } from '../../utils/history';
import { ensureSitesPluginInstalled } from './hostedResourceEditor';

/** Opens a site-building conversation in the main chat, with the request already in the composer. */
export async function startSiteCreation(prompt = '') {
  if (!(await ensureSitesPluginInstalled())) return;
  if (isHybridDual()) {
    try {
      const state = useChatStore.getState();
      const projectId = state.store.chats[state.currentChatId]?.projectId;
      const project = await prepareLocalSiteProject(isLocalProject(projectId) ? projectId : undefined);
      state.enterSiteMode({projectId: project.project_id, projectName: project.project_name});
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('操作失败'));
      return;
    }
  } else {
    useChatStore.getState().enterSiteMode();
  }
  if (prompt) {
    const draft = readComposer();
    composerActions(useComposerStore.getState().activeKey).patch({ input: prompt, document: null, activePlugin: draft.activePlugin });
  }
  useCatalogStore.getState().setPanel('chat');
}

/** Opens a conversation for a published site: bind its source project, and the agent edits inside the project folder and republishes. */
export async function startSiteEdit(site: SiteItem) {
  if (!(await ensureSitesPluginInstalled())) return;

  if (site.local_source) {
    try {
      const source = await openLocalSiteEditor(site.site_id);
      const original = await getSession(source.chat_id);
      const state = useChatStore.getState();
      state.updateStore((store) => ({
        ...store,
        chats: { ...store.chats, [original.id]: {
          ...original, ...store.chats[original.id], siteChat: true,
          projectId: source.project_id, projectName: source.project_name, runTarget: 'local',
        } },
        order: store.order.includes(original.id) ? store.order : [original.id, ...store.order],
      }));
      state.setCurrentChatId(original.id);
      useCatalogStore.getState().setPanel('chat');
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('操作失败'));
    }
    return;
  }

  if (!site.project_id) {
    message.info(t('该站点是旧版本、没有源码工程，无法在线编辑（可新建一个站点替代）'));
    return;
  }

  // 源码工程可能已经被用户删掉了，而站点表里的 project_id 还留着。照旧绑上去，
  // 侧边栏会拿 chat.projectName 兜底造出一个「已删除项目」的分组，新对话就挂在
  // 一个并不存在的项目下（刷新后才消失）。所以先确认工程还在。
  try {
    await getProject(site.project_id);
  } catch {
    message.info(t('该站点的源码工程已被删除，无法在线编辑（可新建一个站点替代）'));
    return;
  }

  // 先找这个站点已有的建站会话：站点是从某段对话里建出来的，「编辑」理应回到那段
  // 对话继续改，而不是每点一次就开一个空白新对话（挑选规则见 pickSiteEditChat）。
  const { store, setCurrentChatId } = useChatStore.getState();
  const existing = pickSiteEditChat(Object.values(store.chats), site.project_id);

  if (existing) {
    setCurrentChatId(existing.id);
  } else {
    useChatStore.getState().enterSiteMode({
      projectId: site.project_id,
      projectName: site.title,
      title: site.title,
    });
  }
  useCatalogStore.getState().setPanel('chat');
}

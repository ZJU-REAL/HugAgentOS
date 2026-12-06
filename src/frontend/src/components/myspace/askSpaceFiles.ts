import { useCatalogStore, useChatStore } from '../../stores';
import { chatDraftKey, readComposer } from '../../stores/composerStore';
import { referenceSpaceFile } from './spaceFilesApi';

/** 用这些文件提问：新开一个对话，把文件放进输入框。 */
export async function askSpaceFiles(space: string, paths: string[]) {
  const files = await Promise.all(paths.map(path => referenceSpaceFile(space, path)));
  useChatStore.getState().newChat();
  useCatalogStore.getState().setPanel('chat');
  readComposer(chatDraftKey(useChatStore.getState().currentChatId)).addImportedSpaceFiles(files);
}

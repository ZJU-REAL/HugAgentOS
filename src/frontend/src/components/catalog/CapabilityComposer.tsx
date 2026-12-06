import { useRef, useState } from 'react';
import { Button, Input } from 'antd';
import { ArrowRight, Plus } from 'lucide-react';
import { useChatStreamingActions } from '../../hooks/chatStreamingContext';
import { t } from '../../i18n';
import { useAgentStore, type UserAgentItem } from '../../stores/agentStore';
import { useChatStore } from '../../stores/chatStore';
import { chatDraftKey, readComposer, useComposerStore, type ComposerDraft } from '../../stores/composerStore';

interface CapabilityComposerProps { placeholder: string; /** 这次对话用哪项能力 */ use: Pick<Partial<ComposerDraft>, 'activeSkill' | 'activePlugin' | 'activeConnector'> | { agent: UserAgentItem } }

/** 在详情页里直接用这项能力：发送后进入新对话。加号把已写的内容带到对话输入框，在那里加文件。 */
export function CapabilityComposer({ placeholder, use }: CapabilityComposerProps) {
  const streaming = useChatStreamingActions();
  const [text, setText] = useState('');
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  const open = () => {
    useChatStore.getState().newChat();
    const chatId = useChatStore.getState().currentChatId;
    if ('agent' in use) {
      const { agent } = use;
      useAgentStore.getState().setCurrentAgent(agent);
      const now = Date.now();
      useChatStore.getState().updateStore(previous => ({
        chats: { ...previous.chats, [chatId]: { id: chatId, title: agent.name, createdAt: now, updatedAt: now, messages: [], agentId: agent.agent_id, agentName: agent.name } },
        order: [chatId, ...(previous.order || []).filter(id => id !== chatId)],
      }));
    }
    const key = chatDraftKey(chatId);
    useComposerStore.getState().activate(key);
    readComposer(key).patch({ input: text.trim(), document: null, ...('agent' in use ? {} : use) });
    return chatId;
  };
  const send = () => {
    if (!text.trim() || !streaming) return;
    void streaming.send({ chatId: open() });
  };

  // 整张卡片都是输入区：点空白处也把光标放进文本框
  const focusInput = (event: React.MouseEvent) => {
    if ((event.target as HTMLElement).closest('button, textarea')) return;
    event.preventDefault();
    inputRef.current?.focus();
  };

  return <div className="jx-libComposer">
    <div onMouseDown={focusInput}>
      <Input.TextArea ref={node => { inputRef.current = node?.resizableTextArea?.textArea ?? null; }} variant="borderless" aria-label={placeholder} placeholder={placeholder} value={text} autoSize={{ minRows: 2, maxRows: 6 }} onChange={event => setText(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send(); } }} />
      <footer>
        <Button type="text" shape="circle" className="jx-iconBtn" aria-label={t('在对话中添加文件')} title={t('在对话中添加文件')} icon={<Plus />} onClick={open} />
        <Button type="text" shape="circle" className={`jx-iconBtn jx-libSend${text.trim() ? ' is-ready' : ''}`} aria-label={t('发送')} disabled={!text.trim()} icon={<ArrowRight />} onClick={send} />
      </footer>
    </div>
  </div>;
}

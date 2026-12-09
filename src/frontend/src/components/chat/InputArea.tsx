import { usePublicChat } from '../../public-chat/PublicChatContext';
import { PublicComposer } from '../../public-chat/PublicComposer';
import React, { useEffect, useRef, useState } from 'react';
import { message } from 'antd';
import { FileText, FolderOpen, Layers, ListChecks, Repeat } from 'lucide-react';
import type { ReferencableChat } from '../../types';
import { SuggestionPopup, type SuggestionRow } from './SuggestionPopup';
import LoopPlanBar from '../loop/LoopPlanBar';
import { useFileDropZone } from '../../hooks/useFileDropZone';
import { CHAT_REFERENCE_MIME } from '../../utils/constants';
import { QueuedMessageCard } from './QueuedMessageCard';
import { ComposerContext } from './ComposerContext';
import { useCatalogStore } from '../../stores/catalogStore';
import { extractClipboardImageFiles } from '../../utils/clipboardFiles';
import { hasChatInvocation } from '../../utils/chatInvocation';
import { isImeKey } from '../../utils/ime';
import { t } from '../../i18n';
import { richEditor } from './composerRichText';
import { pastePlainText, insertClipboardContent } from './composerClipboard';
import { moveCaretToEnd } from './composerEditorDom';
import { createComposerKeyHandler } from './composerKeyboard';
import { ComposerAttachments } from './ComposerAttachments';
import { useVoiceInput } from '../voice/useVoiceInput';
import { useComposerStore } from '../../stores/composerStore';
import { useConversationChatId, useIsCompactConversation } from '../../hooks/useConversationChatId';
import { ComposerToolbar } from './ComposerToolbar';
import { useComposerState } from './useComposerState';
import { useComposerSuggestions } from './useComposerSuggestions';
import { useComposerEditor } from './useComposerEditor';
import type { ComposerOptions, InputAreaProps, SlashEntry } from './composerTypes';
import type { MentionCandidate } from './useAgentMention';
import { useChatLocalPlane } from './useChatLocalPlane';
import { localPlaneBlocked } from '../desktop/hybrid/localPlane';
import { LocalPlaneCenter } from '../desktop/hybrid/LocalPlaneNotice';

const ACTION_ICON = { files: <FolderOpen />, plan: <ListChecks />, workflow: <Layers />, loop: <Repeat /> };

const SLASH_GROUP: Record<SlashEntry['kind'], string> = {
  chat_action: t('操作'), command: t('操作'), skill: t('技能'), plugin: t('插件'), chat: t('引用对话'),
};

function slashRow(entry: SlashEntry): SuggestionRow {
  return { key: `${entry.kind}-${entry.id}`, label: entry.name, group: SLASH_GROUP[entry.kind], extra: entry.extra, title: entry.description || entry.name };
}

function mentionRow(candidate: MentionCandidate): SuggestionRow {
  if (candidate.kind === 'agent') {
    const { agent } = candidate;
    return { key: agent.agent_id, label: agent.name, group: t('智能体'), extra: agent.is_enabled ? undefined : t('未启用'), title: agent.description || agent.name };
  }
  if (candidate.kind === 'file') {
    return { key: `${candidate.file.space}:${candidate.file.path}`, label: candidate.file.name, group: t('文件'), icon: <FileText /> };
  }
  const { id, name, active } = candidate.action;
  return { key: id, label: name, group: id === 'files' ? t('文件') : undefined, icon: ACTION_ICON[id], checked: active };
}

function MainInputArea({
  inputRef, fileInputRef, send, abort, activateQueuedMessage, discardQueuedMessage, continueLoop, handleFileSelect, removeFile,
  placeholder = t('输入问题或需求'),
  mobilePlaceholder,
  disableMention = false,
  chatId: chatIdProp,
  compact: compactProp,
}: InputAreaProps) {
  const scopeChatId = useConversationChatId();
  const scopeCompact = useIsCompactConversation();
  const chatId = chatIdProp ?? scopeChatId;
  const compact = compactProp ?? scopeCompact;

  const options: ComposerOptions = {
    disableMention, abort, chatId, compact, compactContext: () => send('/compact'),
  };
  const state = useComposerState(options);
  const selectFiles: typeof handleFileSelect = (event, ref) => handleFileSelect(event, ref, state.draftKey);
  const removeDraftFile = (index: number) => removeFile(index, state.draftKey);
  const suggestions = useComposerSuggestions(state, options);
  const editor = useComposerEditor(state, suggestions, { inputRef, fileInputRef, send });
  const {
    input, activeMention, activeSkill, activePlugin, activeConnector, activeCommand,
    referencedChats, uploadedFiles, importedSpaceFiles, queuedMessage,
    currentChatId, activeRunId, sending, updateQueuedMessage, quotedFollowUp,
    imageInputRef, suggestedFollowUp,
  } = state;
  const {
    slashVisible, slashEntries, sIdx, mentionVisible, mentionCandidates,
    mentionQuery, mIdx, setMentionVisible, setMIdx,
    setSlashVisible, setSIdx,
  } = suggestions;
  const {
    composingRef, onSlashEntrySelect, onMentionCandidateSelect, editorHostRef, editorRef, syncText,
    isComposing, applyChatReference, setIsComposing,
  } = editor;
  // 本机文件夹对话在本机服务起来之前不能发：框禁用，上面的项目位仍可换到云端。
  const localPlane = useChatLocalPlane(currentChatId);
  const localBlocked = localPlaneBlocked(localPlane);
  const voiceEpoch = useComposerStore(s => s.epoch);
  const voice = useVoiceInput(`${state.draftKey}:${voiceEpoch}`, editor.editorRef);
  const onKeyDown = createComposerKeyHandler(state, suggestions, editor);

  // A new quote (from a message or the file canvas) means the user is about to ask
  // about it: put the caret in the composer. Switching chats only swaps drafts.
  const quoteSeenRef = useRef({ key: state.draftKey, quote: quotedFollowUp });
  useEffect(() => {
    const seen = quoteSeenRef.current;
    quoteSeenRef.current = { key: state.draftKey, quote: quotedFollowUp };
    if (seen.key !== state.draftKey || !quotedFollowUp || seen.quote === quotedFollowUp) return;
    const element = editorRef.current;
    if (!element) return;
    element.focus();
    moveCaretToEnd(element);
  }, [quotedFollowUp, state.draftKey, editorRef]);

  // 引用会话同样是"框里已经有内容"的一种：chip 不产生文本，光看 input 会误判成空，
  // 占位文字就会压在 chip 和后面输入的字上（其余四类早就在这条判断里了）。
  const showPlaceholder = !input.trim() && !activeMention && !activeSkill && !activePlugin
    && !activeConnector && !activeCommand && referencedChats.length === 0 && !isComposing;

  // 命令 chip 自己就是一条完整消息（技能 / 插件 chip 只是修饰，还得再打字），所以框里只有
  // 一个命令 chip 时发送按钮必须是亮的，否则用户只能靠回车才发得出去。
  const composerHasContent = !!input.trim() || !!activeCommand;

  const hasAttachments = uploadedFiles.length > 0 || importedSpaceFiles.length > 0;

  // 上一条回答的首选追问以灰色占位文字出现在空输入框里：Enter 直接发送，Tab 填进框里再改。
  // 框里一有内容（文字、chip、附件）它就让位，不会和用户自己的输入抢 Enter。
  const followUpHint = showPlaceholder && !hasAttachments && !localBlocked && !sending && !voice.busy
    ? suggestedFollowUp : null;
  const shownPlaceholder = localBlocked ? t('本机服务就绪后可以继续') : followUpHint || placeholder;
  const acceptFollowUpHint = (e: React.KeyboardEvent<HTMLDivElement>): boolean => {
    if (!followUpHint || composingRef.current || isImeKey(e)) return false;
    if (e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return false;
    if (e.key === 'Enter') {
      e.preventDefault();
      e.stopPropagation();
      send(followUpHint);
      return true;
    }
    if (e.key === 'Tab') {
      const rich = editorRef.current && richEditor(editorRef.current);
      if (!rich) return false;
      e.preventDefault();
      e.stopPropagation();
      rich.chain().focus('end').insertContent({ type: 'text', text: followUpHint }).run();
      syncText();
      return true;
    }
    return false;
  };
  const canSteerQueued = !!activeRunId
    && !hasAttachments
    && !hasChatInvocation(queuedMessage?.invocation);

  // A terminal run can race with the steer response. Never leave the card in
  // an impossible "waiting for a tool boundary" state once this chat is idle.
  useEffect(() => {
    if (!sending && queuedMessage?.status === 'steering' && !queuedMessage.targetRunId) {
      updateQueuedMessage(currentChatId, (current) => ({
        ...current,
        status: 'queued',
      }));
    }
  }, [currentChatId, queuedMessage?.status, queuedMessage?.targetRunId, sending, updateQueuedMessage]);

  const showStopButton = sending && !composerHasContent;

  // 拖文件到输入区直接作为附件上传，复用点击"浏览"的同一条 handleFileSelect 管线
  // （它只读 e.target.files，合成一个最小 change 事件即可）。
  const { dragActive, dropZoneProps } = useFileDropZone(true, (files) => {
    selectFiles(
      { target: { files } } as unknown as React.ChangeEvent<HTMLInputElement>,
      fileInputRef,
    );
  });

  // 从侧边栏把会话拖进输入框 = 引用它。与文件拖放共用同一个落区：按拖拽携带的类型
  // 分流，会话走引用、文件走附件，侧边栏内部的排序拖拽两者都不认。
  const [chatDragActive, setChatDragActive] = useState(false);
  const chatDragDepth = useRef(0);
  const hasChatPayload = (e: React.DragEvent) =>
    Array.from(e.dataTransfer?.types ?? []).includes(CHAT_REFERENCE_MIME);

  const dropProps = {
    onDragEnter: (e: React.DragEvent) => {
      if (!hasChatPayload(e)) { dropZoneProps.onDragEnter(e); return; }
      e.preventDefault();
      chatDragDepth.current += 1;
      setChatDragActive(true);
    },
    onDragOver: (e: React.DragEvent) => {
      if (!hasChatPayload(e)) { dropZoneProps.onDragOver(e); return; }
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    },
    onDragLeave: (e: React.DragEvent) => {
      if (!hasChatPayload(e)) { dropZoneProps.onDragLeave(e); return; }
      chatDragDepth.current = Math.max(0, chatDragDepth.current - 1);
      if (chatDragDepth.current === 0) setChatDragActive(false);
    },
    onDrop: (e: React.DragEvent) => {
      if (!hasChatPayload(e)) { dropZoneProps.onDrop(e); return; }
      e.preventDefault();
      chatDragDepth.current = 0;
      setChatDragActive(false);
      let dropped: ReferencableChat | null = null;
      try {
        dropped = JSON.parse(e.dataTransfer.getData(CHAT_REFERENCE_MIME)) as ReferencableChat;
      } catch { dropped = null; }
      if (!dropped?.chat_id) return;
      if (dropped.chat_id === currentChatId) {
        void message.info(t('当前会话的内容已经在上下文里，无需引用'));
        return;
      }
      if (referencedChats.some((c) => c.chat_id === dropped.chat_id)) return;
      const ed = editorRef.current;
      if (!ed) return;
      ed.focus();
      moveCaretToEnd(ed);
      applyChatReference(dropped);
    },
  };

  return (
    <div className={`jx-inputArea${compact ? ' jx-inputArea--compact' : ''}`} {...dropProps}>
      {(dragActive || chatDragActive) && <div className="jx-composerDrop" role="status">
        {chatDragActive ? t('释放以引用此对话') : t('拖拽文件到此处上传')}
      </div>}
      {!compact && <LoopPlanBar onContinue={continueLoop} />}
      {queuedMessage && <QueuedMessageCard
        key={queuedMessage.id}
        queued={queuedMessage}
        running={sending}
        canSteer={canSteerQueued}
        onSteer={() => { void activateQueuedMessage?.(currentChatId); }}
        onDelete={() => { void discardQueuedMessage?.(currentChatId); }}
        onEdit={(content) => updateQueuedMessage(currentChatId, (current) => ({ ...current, content }))}
      />}
      <ComposerContext state={state} />
      {/* 还没开始的本机对话：启动中/连不上的状态和修复按钮放在框上方（已开始的对话由 ChatArea 居中显示） */}
      {localBlocked && !compact && !state.chatSummary?.messageCount && <LocalPlaneCenter plane={localPlane} compact />}
      <div className={`jx-composerWrap${localBlocked ? ' is-disabled' : ''}`} inert={localBlocked}>
        <SuggestionPopup label={t('快捷入口与智能体建议')} visible={mentionVisible} rows={mentionCandidates.map(mentionRow)}
          selectedIndex={mIdx} onHover={setMIdx}
          onSelect={(index) => onMentionCandidateSelect(mentionCandidates[index])}
          empty={<>{t('未找到“{query}”', { query: mentionQuery })}
            {!disableMention && <button type="button" className="jx-menuEmpty-action"
              onClick={() => { setMentionVisible(false); useCatalogStore.getState().setPanel('ability_center', 'agents'); }}>{t('新建智能体')}</button>}
          </>} />
        <SuggestionPopup label={t('斜杠命令建议')} visible={slashVisible} rows={slashEntries.map(slashRow)}
          selectedIndex={sIdx} onHover={setSIdx} onSelect={(index) => onSlashEntrySelect(slashEntries[index])} />

        <input ref={fileInputRef} type="file" multiple style={{ display: 'none' }}
          onChange={(e) => selectFiles(e, fileInputRef)} />
        <input ref={imageInputRef} type="file" multiple style={{ display: 'none' }}
          accept="image/png,image/jpeg,image/gif,image/webp,image/bmp,image/svg+xml"
          onChange={(e) => selectFiles(e, imageInputRef)} />

        <ComposerAttachments draftKey={state.draftKey} currentChatId={currentChatId} removeFile={removeDraftFile} />
        <div className="jx-composerBody">
          {/* ContentEditable editor — chips and text live on the same layer */}
          <div
            ref={editorHostRef}
            onCompositionStart={() => { composingRef.current = true; setIsComposing(true); }}
            onCompositionEnd={() => { composingRef.current = false; setIsComposing(false); queueMicrotask(syncText); }}
            onKeyDownCapture={(e) => {
              if (voice.busy && e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault(); e.stopPropagation(); if (voice.phase === 'recording') voice.finish(); return;
              }
              if (acceptFollowUpHint(e)) return;
              onKeyDown(e);
              if (e.key.toLowerCase() === 'v' && (e.ctrlKey || e.metaKey) && e.shiftKey) {
                editorHostRef.current?.setAttribute('data-plain-paste', 'true');
                window.setTimeout(() => editorHostRef.current?.removeAttribute('data-plain-paste'), 1000);
              }
            }}
            onPasteCapture={(e) => {
              const host = editorHostRef.current;
              const plain = host?.getAttribute('data-plain-paste') === 'true';
              host?.removeAttribute('data-plain-paste');
              const rich = editorRef.current && richEditor(editorRef.current);
              if (!rich) return;
              if (plain) {
                e.preventDefault();
                e.stopPropagation();
                pastePlainText(rich, e.clipboardData.getData('text/plain'));
                return;
              }
              const images = extractClipboardImageFiles(e.clipboardData);
              if (images.length) {
                e.preventDefault();
                e.stopPropagation();
                selectFiles(
                  { target: { files: images } } as unknown as React.ChangeEvent<HTMLInputElement>,
                  imageInputRef,
                );
                insertClipboardContent(rich, e.clipboardData);
              }
            }}
            onBlur={() => { setTimeout(() => { setMentionVisible(false); setSlashVisible(false); }, 200); }}
          />
          {showPlaceholder && (
            <div
              className="jx-composerPlaceholder"
              data-placeholder={shownPlaceholder}
              data-mobile-placeholder={localBlocked || followUpHint ? shownPlaceholder : mobilePlaceholder || placeholder}
              aria-hidden="true"
            />
          )}


        </div>
        <ComposerToolbar state={state} editor={editor} options={options} fileInputRef={fileInputRef}
          showStopButton={showStopButton} composerHasContent={composerHasContent} voice={voice} />
      </div>
    </div>
  );
}

export function InputArea(props: InputAreaProps) {
  const publicChat = usePublicChat();
  return publicChat ? <PublicComposer {...props} /> : <MainInputArea {...props} />;
}

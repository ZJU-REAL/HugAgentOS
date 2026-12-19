import React, { useEffect, useRef, useState } from 'react';
import { Button, message } from 'antd';
import { CornerDownRight, FileText, FolderOpen, Layers, ListChecks, Pencil, Repeat, X } from 'lucide-react';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import { PublicComposer } from '../../public-chat/PublicComposer';
import type { ReferencableChat } from '../../types';
import { SuggestionPopup, type SuggestionRow } from './SuggestionPopup';
import LoopPlanBar from '../loop/LoopPlanBar';
import { useFileDropZone } from '../../hooks/useFileDropZone';
import { IconButton } from '../ui';
import type { QueuedChatMessage } from '../../stores/chatStore';
import { chatInvocationMessageProps, hasChatInvocation } from '../../utils/chatInvocation';
import { RichTextField } from './RichTextField';
import { InvocationBadges } from './InvocationBadges';
import { ComposerStrip, Spinner } from './ComposerStrip';
import { ComposerContext } from './ComposerContext';
import { useCatalogStore } from '../../stores/catalogStore';
import { extractClipboardImageFiles } from '../../utils/clipboardFiles';
import { t } from '../../i18n';
import { richEditor } from './composerRichText';
import { insertClipboardContent, pastePlainText } from './composerClipboard';
import { moveCaretToEnd } from './composerEditorDom';
import { createComposerKeyHandler } from './composerKeyboard';
import { ComposerAttachments } from './ComposerAttachments';
import { useVoiceInput } from '../voice/useVoiceInput';
import { useComposerStore } from '../../stores/composerStore';
import { useConversationChatId, useIsCompactConversation } from '../../hooks/useConversationChatId';
import { ComposerToolbar } from './ComposerToolbar';
import { followUpKeyAction, useComposerState } from './useComposerState';
import { useComposerSuggestions } from './useComposerSuggestions';
import { useComposerEditor } from './useComposerEditor';
import type { ComposerOptions, InputAreaProps, SlashEntry } from './composerTypes';
import type { MentionCandidate } from './useAgentMention';
import { useChatLocalPlane } from './useChatLocalPlane';
import { localPlaneBlocked } from '../desktop/hybrid/localPlane';
import { LocalPlaneCenter } from '../desktop/hybrid/LocalPlaneNotice';
import { CHAT_REFERENCE_MIME } from '../../constants/chat';

const ACTION_ICON = { files: <FolderOpen />, plan: <ListChecks />, workflow: <Layers />, loop: <Repeat /> };
const SLASH_GROUP: Record<SlashEntry['kind'], string> = { chat_action: t('操作'), command: t('操作'), skill: t('技能'), plugin: t('插件'), chat: t('引用对话') };

const slashRow = (entry: SlashEntry): SuggestionRow => ({
  key: `${entry.kind}-${entry.id}`, label: entry.name, group: SLASH_GROUP[entry.kind], extra: entry.extra, title: entry.description || entry.name,
});

function mentionRow(candidate: MentionCandidate): SuggestionRow {
  if (candidate.kind === 'agent') {
    const { agent } = candidate;
    return { key: agent.agent_id, label: agent.name, group: t('智能体'), extra: agent.is_enabled ? undefined : t('未启用'), title: agent.description || agent.name };
  }
  if (candidate.kind === 'file') return { key: `${candidate.file.space}:${candidate.file.path}`, label: candidate.file.name, group: t('文件'), icon: <FileText /> };
  const { id, name, active } = candidate.action;
  return { key: id, label: name, group: id === 'files' ? t('文件') : undefined, icon: ACTION_ICON[id], checked: active };
}

function MainInputArea({
  inputRef, fileInputRef, send, abort, activateQueuedMessage, discardQueuedMessage, continueLoop, handleFileSelect, removeFile,
  placeholder = t('输入问题或需求'), mobilePlaceholder, disableMention = false, chatId: chatIdProp, compact: compactProp,
}: InputAreaProps) {
  const scopeChatId = useConversationChatId();
  const scopeCompact = useIsCompactConversation();
  const chatId = chatIdProp ?? scopeChatId;
  const compact = compactProp ?? scopeCompact;
  const options: ComposerOptions = { disableMention, abort, chatId, compact, compactContext: () => send('/compact') };
  const state = useComposerState(options);
  const selectFiles: typeof handleFileSelect = (event, ref) => handleFileSelect(event, ref, state.draftKey);
  const removeDraftFile = (index: number) => removeFile(index, state.draftKey);
  const suggestions = useComposerSuggestions(state, options);
  const editor = useComposerEditor(state, suggestions, { inputRef, fileInputRef, send });
  const {
    input, activeMention, activeSkill, activePlugin, activeConnector, activeCommand,
    referencedChats, uploadedFiles, importedSpaceFiles, queuedMessage,
    currentChatId, activeRunId, sending, updateQueuedMessage, quotedFollowUp, imageInputRef, suggestedFollowUp,
  } = state;
  const { slashVisible, slashEntries, sIdx, mentionVisible, mentionCandidates, mentionQuery, mIdx, setMentionVisible, setMIdx, setSlashVisible, setSIdx } = suggestions;
  const { composingRef, onSlashEntrySelect, onMentionCandidateSelect, editorHostRef, editorRef, syncText, isComposing, applyChatReference, setIsComposing } = editor;

  const localPlane = useChatLocalPlane(currentChatId);
  const localBlocked = localPlaneBlocked(localPlane);
  const voiceEpoch = useComposerStore((s) => s.epoch);
  const voice = useVoiceInput(`${state.draftKey}:${voiceEpoch}`, editor.editorRef);
  const onKeyDown = createComposerKeyHandler(state, suggestions, editor);

  const quoteSeenRef = useRef({ key: state.draftKey, quote: quotedFollowUp });
  useEffect(() => {
    const seen = quoteSeenRef.current;
    quoteSeenRef.current = { key: state.draftKey, quote: quotedFollowUp };
    if (seen.key !== state.draftKey || !quotedFollowUp || seen.quote === quotedFollowUp || !editorRef.current) return;
    editorRef.current.focus();
    moveCaretToEnd(editorRef.current);
  }, [quotedFollowUp, state.draftKey, editorRef]);

  const showPlaceholder = !input.trim() && !activeMention && !activeSkill && !activePlugin && !activeConnector && !activeCommand && !referencedChats.length && !isComposing;
  const composerHasContent = !!input.trim() || !!activeCommand;
  const hasAttachments = uploadedFiles.length > 0 || importedSpaceFiles.length > 0;
  const followUpHint = showPlaceholder && !hasAttachments && !localBlocked && !sending && !voice.busy ? suggestedFollowUp : null;
  const shownPlaceholder = localBlocked ? t('本机服务就绪后可以继续') : followUpHint || placeholder;

  const acceptFollowUpHint = (e: React.KeyboardEvent<HTMLDivElement>): boolean => {
    const action = composingRef.current ? null : followUpKeyAction(e, followUpHint);
    if (!action || !followUpHint) return false;
    if (action === 'send') { e.preventDefault(); e.stopPropagation(); send(followUpHint); return true; }
    const rich = editorRef.current && richEditor(editorRef.current);
    if (!rich) return false;
    e.preventDefault(); e.stopPropagation();
    rich.chain().focus('end').insertContent({ type: 'text', text: followUpHint }).run();
    syncText();
    return true;
  };
  const canSteerQueued = !!activeRunId && !hasAttachments && !hasChatInvocation(queuedMessage?.invocation);

  useEffect(() => {
    if (!sending && queuedMessage?.status === 'steering' && !queuedMessage.targetRunId) {
      updateQueuedMessage(currentChatId, (cur) => ({ ...cur, status: 'queued' }));
    }
  }, [currentChatId, queuedMessage?.status, queuedMessage?.targetRunId, sending, updateQueuedMessage]);

  const { dragActive, dropZoneProps } = useFileDropZone(true, (files) => {
    selectFiles({ target: { files } } as unknown as React.ChangeEvent<HTMLInputElement>, fileInputRef);
  });
  const [chatDragActive, setChatDragActive] = useState(false);
  const chatDragDepth = useRef(0);
  const hasChatPayload = (e: React.DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes(CHAT_REFERENCE_MIME);

  const dropProps = {
    onDragEnter: (e: React.DragEvent) => { if (!hasChatPayload(e)) { dropZoneProps.onDragEnter(e); return; } e.preventDefault(); chatDragDepth.current += 1; setChatDragActive(true); },
    onDragOver: (e: React.DragEvent) => { if (!hasChatPayload(e)) { dropZoneProps.onDragOver(e); return; } e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; },
    onDragLeave: (e: React.DragEvent) => { if (!hasChatPayload(e)) { dropZoneProps.onDragLeave(e); return; } chatDragDepth.current = Math.max(0, chatDragDepth.current - 1); if (!chatDragDepth.current) setChatDragActive(false); },
    onDrop: (e: React.DragEvent) => {
      if (!hasChatPayload(e)) { dropZoneProps.onDrop(e); return; }
      e.preventDefault(); chatDragDepth.current = 0; setChatDragActive(false);
      let dropped: ReferencableChat | null = null;
      try { dropped = JSON.parse(e.dataTransfer.getData(CHAT_REFERENCE_MIME)) as ReferencableChat; } catch { dropped = null; }
      if (!dropped?.chat_id) return;
      if (dropped.chat_id === currentChatId) { void message.info(t('当前会话的内容已经在上下文里，无需引用')); return; }
      if (referencedChats.some((c) => c.chat_id === dropped.chat_id) || !editorRef.current) return;
      editorRef.current.focus(); moveCaretToEnd(editorRef.current); applyChatReference(dropped);
    },
  };

  return (
    <div className={`jx-inputArea${compact ? ' jx-inputArea--compact' : ''}`} {...dropProps}>
      {(dragActive || chatDragActive) && <div className="jx-composerDrop" role="status">{chatDragActive ? t('释放以引用此对话') : t('拖拽文件到此处上传')}</div>}
      {!compact && <LoopPlanBar onContinue={continueLoop} />}
      {queuedMessage && <QueuedMessageCard key={queuedMessage.id} queued={queuedMessage} running={sending} canSteer={canSteerQueued}
        onSteer={() => void activateQueuedMessage?.(currentChatId)} onDelete={() => void discardQueuedMessage?.(currentChatId)}
        onEdit={(content) => updateQueuedMessage(currentChatId, (cur) => ({ ...cur, content }))} />}
      <ComposerContext state={state} />
      {localBlocked && !compact && !state.chatSummary?.messageCount && <LocalPlaneCenter plane={localPlane} compact />}
      <div className={`jx-composerWrap${localBlocked ? ' is-disabled' : ''}`} inert={localBlocked}>
        <SuggestionPopup label={t('快捷入口与智能体建议')} visible={mentionVisible} rows={mentionCandidates.map(mentionRow)}
          selectedIndex={mIdx} onHover={setMIdx} onSelect={(i) => onMentionCandidateSelect(mentionCandidates[i])}
          empty={<>{t('未找到“{query}”', { query: mentionQuery })}{!disableMention && <button type="button" className="jx-menuEmpty-action"
            onClick={() => { setMentionVisible(false); useCatalogStore.getState().setPanel('ability_center', 'agents'); }}>{t('新建智能体')}</button>}</>} />
        <SuggestionPopup label={t('斜杠命令建议')} visible={slashVisible} rows={slashEntries.map(slashRow)}
          selectedIndex={sIdx} onHover={setSIdx} onSelect={(i) => onSlashEntrySelect(slashEntries[i])} />
        <input ref={fileInputRef} type="file" multiple style={{ display: 'none' }} onChange={(e) => selectFiles(e, fileInputRef)} />
        <input ref={imageInputRef} type="file" multiple style={{ display: 'none' }} accept="image/png,image/jpeg,image/gif,image/webp,image/bmp,image/svg+xml" onChange={(e) => selectFiles(e, imageInputRef)} />
        <ComposerAttachments draftKey={state.draftKey} currentChatId={currentChatId} removeFile={removeDraftFile} />
        <div className="jx-composerBody">
          <div ref={editorHostRef}
            onCompositionStart={() => { composingRef.current = true; setIsComposing(true); }}
            onCompositionEnd={() => { composingRef.current = false; setIsComposing(false); queueMicrotask(syncText); }}
            onKeyDownCapture={(e) => {
              if (voice.busy && e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); e.stopPropagation(); if (voice.phase === 'recording') voice.finish(); return; }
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
              if (plain) { e.preventDefault(); e.stopPropagation(); pastePlainText(rich, e.clipboardData.getData('text/plain')); return; }
              const images = extractClipboardImageFiles(e.clipboardData);
              if (images.length) {
                e.preventDefault(); e.stopPropagation();
                selectFiles({ target: { files: images } } as unknown as React.ChangeEvent<HTMLInputElement>, imageInputRef);
                insertClipboardContent(rich, e.clipboardData);
              }
            }}
            onBlur={() => { setTimeout(() => { setMentionVisible(false); setSlashVisible(false); }, 200); }} />
          {showPlaceholder && <div className="jx-composerPlaceholder" data-placeholder={shownPlaceholder}
            data-mobile-placeholder={localBlocked || followUpHint ? shownPlaceholder : mobilePlaceholder || placeholder} aria-hidden="true" />}
        </div>
        <ComposerToolbar state={state} editor={editor} options={options} fileInputRef={fileInputRef}
          showStopButton={sending && !composerHasContent} composerHasContent={composerHasContent} voice={voice} />
      </div>
    </div>
  );
}

export function InputArea(props: InputAreaProps) {
  return usePublicChat() ? <PublicComposer {...props} /> : <MainInputArea {...props} />;
}

function QueuedMessageCard({ queued, running, canSteer, onSteer, onDelete, onEdit }: {
  queued: QueuedChatMessage; running: boolean; canSteer: boolean; onSteer: () => void; onDelete: () => void; onEdit: (content: string) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const save = () => { const next = draft?.trim(); if (next) { onEdit(next); setDraft(null); } };
  if (draft !== null) {
    return <div className="jx-strip jx-queueEdit">
      <CornerDownRight />
      <RichTextField className="jx-queuedMessage-editor" label={t('编辑消息')} value={draft} onChange={setDraft} onSubmit={save} onCancel={() => setDraft(null)} />
      <Button type="text" size="small" onClick={() => setDraft(null)}>{t('取消')}</Button>
      <Button type="primary" size="small" disabled={!draft.trim()} onClick={save}>{t('保存')}</Button>
    </div>;
  }
  const waiting = running && (!canSteer || hasChatInvocation(queued.invocation));
  const idle = queued.status === 'queued';
  return <div className="jx-queuedMessage jx-revealHost">
    <ComposerStrip revealActions icon={idle ? <CornerDownRight /> : <Spinner />}
      title={<><InvocationBadges {...chatInvocationMessageProps(queued.invocation ?? {})} /><span title={queued.content}>{queued.content}</span></>}
      detail={!idle ? (queued.status === 'steering' ? t('正在插入') : t('正在继续执行')) : waiting ? t('本轮结束后发送') : undefined}
      actions={queued.status !== 'applied' && <>
        {idle && !waiting && <Button size="small" onClick={onSteer} title={running ? t('中止正在执行的工具，立即发送给模型') : undefined}>{t('立即发送')}</Button>}
        {idle && <IconButton label={t('编辑消息')} icon={<Pencil />} onClick={() => setDraft(queued.content)} />}
        <IconButton label={t('删除待发送消息')} icon={<X />} onClick={onDelete} />
      </>} />
  </div>;
}

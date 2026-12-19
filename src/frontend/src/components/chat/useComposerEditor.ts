import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Node as ProseMirrorNode } from '@tiptap/pm/model';
import { message } from 'antd';
import { useChatStore } from '../../stores';
import { readComposer, useComposerStore, type ComposerDraft } from '../../stores/composerStore';
import { snapshotComposer, restoreComposer, sameDocument } from './composerDocument';
import type { UserAgentItem } from '../../stores/agentStore';
import type { InstalledPluginItem, ReferencableChat } from '../../types';
import type { MentionCandidate } from './useAgentMention';
import { referenceSpaceFile } from '../myspace/spaceFilesApi';
import { useStableCallback } from '../../hooks/useStableCallback';
import { useChatFork } from '../../hooks/useChatFork';
import { classifyForkCommand } from '../../utils/chatForkCommands';
import { composeCommandMessage, isProjectInitCommand } from '../../utils/projectCommands';
import { createRichEditor, disposeRichEditor, richEditor } from './composerRichText';
import '../../styles/composer-rich.css';
import { t } from '../../i18n';
import { moveCaretToEnd, removeChipsOfType, insertChipAtCursor, removeQueryAtCursor } from './composerEditorDom';
import type { ComposerState } from './useComposerState';
import type { ComposerSuggestions } from './useComposerSuggestions';
import type { InputAreaProps, SlashEntry } from './composerTypes';
import { CHAT_CHIP_ICON } from '../../constants/chat';

export function useComposerEditor(state: ComposerState, suggestions: ComposerSuggestions, {
  inputRef, fileInputRef, send,
}: Pick<InputAreaProps, 'inputRef' | 'fileInputRef' | 'send'>) {
  const {
    setActiveMention, setActiveSkill, setActivePlugin, setActiveConnector, setActiveCommand,
    activeLocalMode, draftKey, setMySpaceImportOpen, setLoopMode, onEnterMode, canInitProject, addReferencedChat, currentChatId,
  } = state;
  const { mentionInputChange, slashInputChange, setMentionVisible, setSlashVisible } = suggestions;
  const onMentionInput = useStableCallback(mentionInputChange);
  const onSlashInput = useStableCallback(slashInputChange);
  const { forkChat, pending: forkPending } = useChatFork(currentChatId);
  const editorHostRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<HTMLDivElement>(null);
  const currentUserId = useChatStore((s) => s.currentUserId);
  const epoch = useComposerStore((s) => s.epoch);
  const contextKey = currentUserId + ':' + epoch + ':' + draftKey;
  const composingRef = useRef(false);
  const [composition, setComposition] = useState({ contextKey, active: false });
  const isComposing = composition.contextKey === contextKey && composition.active;
  const setIsComposing = (active: boolean) => setComposition({ contextKey, active });
  const publishRef = useRef<{ key: string; flush: () => void }>({ key: '', flush: () => {} });
  const restoreRef = useRef<(draft: ComposerDraft) => void>(() => {});
  const seenDraftRef = useRef<ReturnType<typeof readComposer> | null>(null);

  useLayoutEffect(() => {
    if (!editorHostRef.current) return;
    composingRef.current = false;
    let frame = 0, restoring = true, dirty = false;
    const actions = readComposer(draftKey);
    let suggestedInput = actions.input;
    let publishedDoc: ProseMirrorNode | null = null;
    const rich = createRichEditor(editorHostRef.current, () => { if (!restoring) { dirty = true; publish(); } });
    const publish = () => {
      if (rich.isDestroyed || !dirty) return;
      const before = readComposer(draftKey);
      const seen = seenDraftRef.current;
      if (seen?.key === draftKey && (before.input !== seen.input || before.document !== seen.document)) return;
      if (publishedDoc && rich.state.doc.eq(publishedDoc)) return;
      const next = snapshotComposer(rich);
      if (sameDocument(before.document, next.document ?? null)) { publishedDoc = rich.state.doc; return; }
      dirty = false;
      publishedDoc = rich.state.doc;
      seenDraftRef.current = { ...before, ...next };
      actions.patch(next);
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        frame = 0;
        if (!composingRef.current && !rich.isDestroyed && !rich.isActive('codeBlock') && !rich.isActive('code')) {
          onMentionInput(next.input ?? '', suggestedInput);
          onSlashInput(next.input ?? '', suggestedInput);
          suggestedInput = next.input ?? '';
        }
      });
    };
    const flush = () => { cancelAnimationFrame(frame); frame = 0; publish(); };
    publishRef.current = { key: draftKey, flush };
    editorRef.current = rich.view.dom as HTMLDivElement;
    restoreRef.current = (draft) => {
      restoring = true;
      cancelAnimationFrame(frame); frame = 0; dirty = false;
      restoreComposer(rich, draft);
      publishedDoc = null;
      suggestedInput = draft.input;
      restoring = false;
      seenDraftRef.current = readComposer(draftKey);
    };
    restoreRef.current(actions);
    const element = rich.view.dom;
    element.addEventListener('blur', flush);
    return () => {
      flush();
      element.removeEventListener('blur', flush);
      if (editorRef.current === element) editorRef.current = null;
      composingRef.current = false;
      disposeRichEditor(rich);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contextKey]);

  function syncText() {
    if (useComposerStore.getState().epoch === epoch && publishRef.current.key === draftKey) publishRef.current.flush();
  }

  useEffect(() => {
    const element = editorRef.current;
    const rich = element && richEditor(element);
    if (!rich || composingRef.current) return;
    const draft = readComposer(draftKey);
    const seen = seenDraftRef.current;
    if (seen && draft.input === seen.input && sameDocument(draft.document, seen.document)
      && draft.activeMention === seen.activeMention && draft.activeSkill === seen.activeSkill
      && draft.activePlugin === seen.activePlugin && draft.activeConnector === seen.activeConnector
      && draft.activeCommand === seen.activeCommand && draft.referencedChats === seen.referencedChats) return;
    restoreRef.current(draft);
    if (document.activeElement === element) moveCaretToEnd(element!);
  });

  const externalEditorRef = inputRef as React.RefObject<HTMLElement | null>;
  useEffect(() => {
    externalEditorRef.current = editorRef.current;
    return () => { externalEditorRef.current = null; };
  }, [externalEditorRef, contextKey]);

  const withMenuCaret = (fn: (ed: HTMLDivElement) => void) => {
    const ed = editorRef.current;
    if (!ed) return;
    ed.focus();
    moveCaretToEnd(ed);
    fn(ed);
  };
  const withSlashQuery = (fn: (ed: HTMLDivElement) => void) => {
    const ed = editorRef.current;
    if (!ed) return;
    removeQueryAtCursor(ed, '/');
    fn(ed);
  };

  function applyMention(ed: HTMLDivElement, agent: UserAgentItem) {
    insertChipAtCursor(ed, '@', agent.name, 'jx-editorChip--mention', 'mention', agent.agent_id, undefined, { id: agent.agent_id, name: agent.name });
    setActiveMention({ id: agent.agent_id, name: agent.name });
    setMentionVisible(false); syncText(); ed.focus();
  }
  function applySkill(ed: HTMLDivElement, id: string, name: string) {
    insertChipAtCursor(ed, '/', name, 'jx-editorChip--skill', 'skill', id, undefined, { id, name });
    setActiveSkill({ id, name });
    setSlashVisible(false); syncText(); ed.focus();
  }
  function applyPlugin(ed: HTMLDivElement, p: InstalledPluginItem) {
    insertChipAtCursor(ed, '/', p.name, 'jx-editorChip--plugin', 'plugin', p.install_id, undefined, { id: p.install_id, name: p.name });
    setActivePlugin({ id: p.install_id, name: p.name });
    setSlashVisible(false); syncText(); ed.focus();
  }
  function applyConnector(ed: HTMLDivElement, id: string, name: string) {
    removeChipsOfType(ed, 'connector');
    insertChipAtCursor(ed, 'MCP', name, 'jx-editorChip--connector', 'connector', id, undefined, { id, name });
    setActiveConnector({ id, name });
    syncText(); ed.focus();
  }
  function applyChatReference(chat: ReferencableChat) {
    const ed = editorRef.current;
    if (!ed) return;
    insertChipAtCursor(ed, '', chat.title, 'jx-editorChip--chat', 'chat', chat.chat_id, CHAT_CHIP_ICON, chat);
    addReferencedChat(chat); syncText();
  }

  function onMentionCandidateSelect(candidate: MentionCandidate) {
    const ed = editorRef.current;
    if (candidate.kind === 'agent') { if (ed) { removeQueryAtCursor(ed, '@'); applyMention(ed, candidate.agent); } return; }
    if (ed) removeQueryAtCursor(ed, '@');
    setMentionVisible(false); syncText();
    if (candidate.kind === 'file') {
      referenceSpaceFile(candidate.file.space, candidate.file.path)
        .then((file) => readComposer(draftKey).addImportedSpaceFiles([file]))
        .catch((err: unknown) => { void message.error(err instanceof Error ? err.message : String(err)); });
      return;
    }
    if (candidate.action.id === 'files') {
      if (activeLocalMode) fileInputRef.current?.click(); else setMySpaceImportOpen(true);
      return;
    }
    if (candidate.action.id === 'loop') setLoopMode(true); else onEnterMode(candidate.action.id);
    requestAnimationFrame(() => ed?.focus());
  }

  const onPickAgentFromMenu = (agent: UserAgentItem) => withMenuCaret((ed) => applyMention(ed, agent));
  const onPickSkillFromMenu = (id: string, name: string) => withMenuCaret((ed) => applySkill(ed, id, name));
  const onPickPluginFromMenu = (p: InstalledPluginItem) => withMenuCaret((ed) => applyPlugin(ed, p));
  const onPickConnectorFromMenu = (id: string, name: string) => withMenuCaret((ed) => applyConnector(ed, id, name));

  const runFork = async () => { await forkChat(undefined, { clearInput: readComposer(draftKey).input }); };

  function sendFromComposer() {
    syncText();
    const { input: composerText, activeCommand: pendingCommand } = readComposer(draftKey);
    const forkCommand = classifyForkCommand(composerText);
    if (forkCommand) {
      if (forkCommand === 'invalid') void message.warning(t('用法：/fork（不支持参数）')); else void runFork();
      return;
    }
    const value = composeCommandMessage(composerText, pendingCommand);
    if (isProjectInitCommand(value) && !canInitProject) {
      void message.warning(t('请在有编辑权限的具体项目中使用普通对话，并移除已选择的能力后初始化指令'));
      return;
    }
    send();
  }

  function onSlashEntrySelect(entry: SlashEntry) {
    if (entry.kind === 'chat_action') { setSlashVisible(false); void runFork(); return; }
    if (entry.kind === 'chat') { withSlashQuery(() => { applyChatReference(entry.chat); setSlashVisible(false); }); return; }
    if (entry.kind === 'command') {
      if (isProjectInitCommand(entry.command.message) && !canInitProject) return;
      withSlashQuery((ed) => {
        insertChipAtCursor(ed, '/', entry.command.label, 'jx-editorChip--command', 'command', entry.command.id, undefined, entry.command);
        setActiveCommand(entry.command); setSlashVisible(false); syncText(); ed.focus();
      });
      return;
    }
    if (entry.kind === 'plugin') { withSlashQuery((ed) => applyPlugin(ed, entry.plugin)); return; }
    withSlashQuery((ed) => applySkill(ed, entry.id, entry.name));
  }

  return {
    editorHostRef, editorRef, composingRef, isComposing, setIsComposing, syncText,
    onMentionCandidateSelect, onPickAgentFromMenu, onPickSkillFromMenu,
    onPickPluginFromMenu, onPickConnectorFromMenu, sendFromComposer,
    applyChatReference, onSlashEntrySelect, forkPending,
  };
}

export type ComposerEditor = ReturnType<typeof useComposerEditor>;

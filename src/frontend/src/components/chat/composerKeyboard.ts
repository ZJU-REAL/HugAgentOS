import type React from 'react';
import { isImeKey } from '../../utils/ime';
import { handleComposerNewline } from './composerEditingKeys';
import { richEditor } from './composerRichText';
import { getEditorText, removeChipsOfType } from './composerEditorDom';
import type { ComposerState } from './useComposerState';
import type { ComposerSuggestions } from './useComposerSuggestions';
import type { ComposerEditor } from './useComposerEditor';

export function createComposerKeyHandler(
  state: ComposerState, suggestions: ComposerSuggestions, editor: ComposerEditor,
) {
  const {
    setActiveMention, setActiveSkill, setActivePlugin, setActiveConnector,
    setActiveCommand, removeReferencedChat,
  } = state;
  const {
    slashVisible, slashEntries, sIdx, slashKeyDown, mentionVisible, mentionCandidates,
    mIdx, setMentionVisible, mentionKeyDown,
  } = suggestions;
  const {
    composingRef, onSlashEntrySelect, onMentionCandidateSelect, editorRef, syncText, sendFromComposer,
  } = editor;
  return function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    // Let the IME own every key while it is composing. In particular, Enter and
    // Tab may confirm a candidate instead of sending or selecting a popup item.
    if (composingRef.current || isImeKey(e)) return;

    const rich = editorRef.current ? richEditor(editorRef.current) : undefined;
    if (e.key === 'Enter' && e.shiftKey && rich) {
      e.preventDefault();
      handleComposerNewline(rich);
      return;
    }

    if (slashVisible && slashEntries.length > 0 && (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey))) {
      e.preventDefault();
      onSlashEntrySelect(slashEntries[sIdx] || slashEntries[0]);
      return;
    }
    if (slashVisible && slashKeyDown(e, slashEntries.length)) return;

    if (mentionVisible && mentionCandidates.length > 0
      && (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey))) {
      e.preventDefault();
      onMentionCandidateSelect(mentionCandidates[mIdx] || mentionCandidates[0]);
      return;
    }
    if (mentionVisible && e.key === 'Escape') {
      e.preventDefault();
      setMentionVisible(false);
      return;
    }
    if (mentionVisible) {
      mentionKeyDown(e);
      if (e.defaultPrevented) return;
    }

    // Backspace: if editor only has chip(s) and maybe whitespace, remove last chip
    const ed = editorRef.current;
    if (e.key === 'Backspace' && ed && !getEditorText(ed).trim()) {
      const last = Array.from(ed.querySelectorAll<HTMLElement>('[data-chip]')).at(-1);
      if (last) {
        const type = last.dataset.chip;
        if (type) removeChipsOfType(ed, type);
        if (type === 'mention') setActiveMention(null);
        if (type === 'skill') setActiveSkill(null);
        if (type === 'plugin') setActivePlugin(null);
        if (type === 'connector') setActiveConnector(null);
        if (type === 'command') setActiveCommand(null);
        if (type === 'chat' && last.dataset.chipId) removeReferencedChat(last.dataset.chipId);
        e.preventDefault();
        syncText();
        return;
      }
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendFromComposer();
    }
  };
}

import { t } from '../src/i18n';
import { chatDraftKey, readComposer } from '../src/stores/composerStore';
/* eslint-disable react-refresh/only-export-components -- SSR test harness captures hook actions for event assertions without a browser renderer. */
import assert from 'node:assert/strict';
import React from 'react';
import { renderToString } from 'react-dom/server';
import { message } from 'antd';
import type { ComposerOptions } from '../src/components/chat/composerTypes';

import { installDomGlobals, makeChat, recordFetch, storeOf } from './lib/ts-test-helpers';
installDomGlobals();
const { useChatStore } = await import('../src/stores/chatStore');
const { useComposerState } = await import('../src/components/chat/useComposerState');
const { useComposerSuggestions } = await import('../src/components/chat/useComposerSuggestions');
const { useComposerEditor } = await import('../src/components/chat/useComposerEditor');
const { createComposerKeyHandler } = await import('../src/components/chat/composerKeyboard');

// SSR invokes the real hooks without firing unrelated catalog-loading effects.
let state!: ReturnType<typeof useComposerState>;
let suggestions!: ReturnType<typeof useComposerSuggestions>;
let editor!: ReturnType<typeof useComposerEditor>;
let generations = 0;
function Harness({ options }: { options: ComposerOptions }) {
  // Zustand's server snapshot intentionally stays at store initialization. Supply
  // the current chat snapshot to these browser event handlers explicitly.
  state = {
    ...useComposerState(options), ...useChatStore.getState(), ...readComposer(chatDraftKey('source')), draftKey:chatDraftKey('source'),
    _currentChat: useChatStore.getState().currentChat(),
  };
  suggestions = useComposerSuggestions(state, options);
  editor = useComposerEditor(state, suggestions, {
    inputRef: { current: null }, fileInputRef: { current: null },
    send: () => { generations += 1; },
  });
  return null;
}

let postCount = 0;
const notices: unknown[] = [];
for (const level of ['success', 'warning', 'error', 'info'] as const) {
  message[level] = ((value: unknown) => { notices.push(value); return () => {}; }) as typeof message[typeof level];
}
recordFetch(({ url }) => {
  if (!url.endsWith('/fork')) return { items: [], pagination: { has_next: false } };
  const chat_id = `branch-${++postCount}`;
  return {
    chat_id, title: 'Source · 分支', user_id: 'fork-composer-user',
    metadata: { fork: { source_chat_id: 'source', source_message_id: 'reply', source_chat_seq: 2, message_count: 2 } },
  };
});
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));
function mount(input: string, projectId?: string) {
  useChatStore.setState({
    currentUserId: 'fork-composer-user', currentChatId: 'source', sending: false,
    store: storeOf(makeChat('source', { projectId })), backendSessionIds: new Set(['source']),
    planMode: false, loopMode: false,
  });
  readComposer(chatDraftKey('source')).setInput(input);
  renderToString(<Harness options={{ disableMention: false }} />);
}
function keyEvent(key = 'Enter', isComposing = false): React.KeyboardEvent<HTMLDivElement> {
  const event = {
    key, shiftKey: false, defaultPrevented: false,
    nativeEvent: { isComposing, keyCode: isComposing ? 229 : 13 },
    preventDefault() { this.defaultPrevented = true; },
  };
  return event as unknown as React.KeyboardEvent<HTMLDivElement>;
}

mount('/fork', 'project-1');
createComposerKeyHandler(state, { ...suggestions, slashVisible: true, sIdx: 0 }, editor)(keyEvent());
await settle();
assert.equal(postCount, 1, 'Enter selects the visible fork menu action');

mount(' /fork ');
createComposerKeyHandler(state, suggestions, editor)(keyEvent());
await settle();
assert.equal(postCount, 2, 'hidden-menu Enter intercepts an exact trimmed command');

mount('/fork');
createComposerKeyHandler(state, suggestions, editor)(keyEvent('Enter', true));
await settle();
assert.equal(postCount, 2, 'IME confirmation must not fork');

mount('/fork');
editor.sendFromComposer();
editor.sendFromComposer();
await settle();
assert.equal(postCount, 3, 'two clicks share the mutation lock');

mount('/fork extra');
editor.sendFromComposer();
await settle();
assert.equal(postCount, 3);
assert.equal(readComposer().input, '/fork extra');
assert.ok(notices.includes(t('用法：/fork（不支持参数）')));
assert.equal(generations, 0);
mount('Please explain /fork');
editor.sendFromComposer();
assert.equal(generations, 1, 'ordinary text mentioning the command is still sent');

mount('/init');
editor.sendFromComposer();
assert.equal(generations, 1, '/init still enforces project permissions');
assert.equal(postCount, 3);
console.log('fork composer tests passed');

import assert from 'node:assert/strict';
import { buildConversationTurns } from '../src/utils/conversationNavigation';
import type { ChatMessage } from '../src/types';

const user = (uid: string, content: string, ts: number, extra: Partial<ChatMessage> = {}): ChatMessage => ({ role: 'user', uid, content, ts, ...extra });
const reply = (uid: string, content: string, ts: number, extra: Partial<ChatMessage> = {}): ChatMessage => ({ role: 'assistant', uid, content, ts, ...extra });
const thinking = [{ content: 'Private reasoning' }];

// 后端把同一轮的提问与回答建在同一时刻：导航锚点必须落在身份上，不能落在时间上。
assert.deepEqual(buildConversationTurns([
  reply('m1', 'Older partial reply', 1),
  user('m2', 'First question', 2),
  reply('m3', '**First** answer', 2, { thinking }),
  user('m4', '', 2, { attachments: [{ name: 'report.pdf' }] }),
  reply('m5', '', 2, { segments: [{ type: 'text', content: 'Visible answer' }] }),
  user('m6', 'Pending question', 3),
  reply('m7', '', 3, { isStreaming: true, thinking, segments: [{ type: 'thinking', content: 'Private reasoning' }] }),
]), [
  { uid: 'm2', title: 'First question', preview: 'First answer' },
  { uid: 'm4', title: 'report.pdf', preview: 'Visible answer' },
  { uid: 'm6', title: 'Pending question', preview: '' },
]);
console.log('conversation navigation checks passed');

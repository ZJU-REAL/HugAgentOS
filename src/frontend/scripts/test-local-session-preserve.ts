import assert from 'node:assert/strict';

import { makeChat, storeOf } from './lib/ts-test-helpers';
import { preservedChatsOnRebuild } from '../src/utils/sessionRebuild';
import type { ChatItem } from '../src/types';

const messages = [{ role: 'user', content: 'hi' }] as ChatItem['messages'];
const local = makeChat('local-1', { runTarget: 'local', title: 'renamed' });
const preserve = (cloudIds: string[], live: ChatItem[], snapshot: ChatItem[] = []) => preservedChatsOnRebuild(
  new Set(cloudIds), storeOf(...live), storeOf(...snapshot), (_id, chat) => chat.runTarget === 'local',
);

// 回归主场景：本机会话只有标题没有正文，云端列表回来重建侧边栏时不能把它扫掉。
assert.equal(preserve(['cloud-1'], [local]).chats['local-1'], local);
// 刷新后只在 localStorage 快照里的本机会话同样留下。
assert.deepEqual(preserve([], [], [local]).order, ['local-1']);
// 两边都有时只保留一次，以现场那份为准（标题可能刚改过）。
const both = preserve([], [local], [makeChat('local-1', { runTarget: 'local', title: 'old' })]);
assert.deepEqual(both.order, ['local-1']);
assert.equal(both.chats['local-1'].title, 'renamed');
// 有内容的草稿留下；空壳、云端名单里已有的、自动化历史条目不保留。
assert.deepEqual(preserve(['cloud-1'], [
  makeChat('draft', { messages }),
  makeChat('empty'),
  makeChat('cloud-1', { messages }),
  makeChat('auto-1', { runTarget: 'local', automationRun: true }),
]).order, ['draft']);

console.log('local session preserve: all assertions passed');

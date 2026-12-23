import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { installDomGlobals, makeChat, storeOf } from './lib/ts-test-helpers';
import { hasActiveSelectionIn, nextFollowState, SCROLL_RESUME_THRESHOLD, type FollowScrollState } from '../src/utils/scroll';
import { morphChildren } from '../src/utils/domPatch';
import { firstOrdinaryChatId, pickSiteEditChat } from '../src/utils/history';
import { resolveSiteModeActive } from '../src/utils/chatMode';
import { markResolvedPlanPreviews } from '../src/utils/planHistory';
import { finishSubagentToolCall } from '../src/utils/streamSegments';
import { skillRowName } from '../src/utils/skillToolLabel';
import type { ChatMessage, ToolCall } from '../src/types';

// ── 读 SKILL.md 加载技能时，"激活技能：" 后面要有技能名 ──
{
  const card = { kind: 'skill_detail', skill_id: 'html5-mini-game', name: '网页小游戏' };
  assert.equal(skillRowName({ skill_name: 'docx' }, card), 'docx');
  assert.equal(skillRowName({ file_path: '/workspace/skills/html5-mini-game/SKILL.md' }, card), '网页小游戏');
  assert.equal(skillRowName(undefined, { skill_id: 'html5-mini-game' }), 'html5-mini-game');
}

// ── 流式输出中往上滚，界面不许被强制拉回底部 ──
{
  let state: FollowScrollState = { userScrolledUp: false, lastScrollTop: 1000 };
  const steps: [number, number, boolean, string][] = [
    [1000 - SCROLL_RESUME_THRESHOLD, SCROLL_RESUME_THRESHOLD, false, '底部附近的抖动不算离开底部'],
    [940, 60, true, '一次小滚轮就脱离跟随'],
    [940, 300, true, '内容继续变长，不许自己恢复跟随'],
    [2000, 0, false, '用户自己滚回底部才恢复'],
    [1400, 0, false, '截断消息让浏览器回夹 scrollTop，人还贴在底部，不算滚走'],
  ];
  for (const [scrollTop, distanceFromBottom, expected, reason] of steps) {
    state = nextFollowState(state, { scrollTop, distanceFromBottom });
    assert.equal(state.userScrolledUp, expected, reason);
  }
}

// 认证检查期间滚动容器还没渲染：挂载时一次性 querySelector 拿到 null，监听器永远挂不上，
// 流式增高照旧把页面拽回底部。容器必须经回调 ref 一路交到依赖它的 effect。
{
  const read = (file: string) => readFileSync(`src/${file}`, 'utf8');
  assert.match(read('applicationPages.tsx'), /onViewportMount=\{state\.handleContentRef\}/);
  assert.match(read('components/chat/ChatArea.tsx'), /onViewportMount=\{onViewportMount\}/);
  assert.match(read('components/chat/ConversationView.tsx'), /className="jx-chatViewport" ref=\{mountViewport\}/);
  assert.match(read('hooks/useChatViewport.ts'), /content\.addEventListener\('wheel'[\s\S]{0,900}?\}, \[contentEl\]\);/);
}

// ── 拖选正文时不许把页面拽回底部 ──
{
  const inside = {} as Node;
  const list = { contains: (node: Node) => node === inside } as HTMLElement;
  const selection = (isCollapsed: boolean, node: Node) => ({
    isCollapsed, rangeCount: 1, getRangeAt: () => ({ commonAncestorContainer: node }),
  }) as unknown as Selection;
  assert.equal(hasActiveSelectionIn(list, selection(false, inside)), true);
  assert.equal(hasActiveSelectionIn(list, selection(true, inside)), false, '只是点了一下不算选中');
  assert.equal(hasActiveSelectionIn(list, selection(false, {} as Node)), false, '消息区之外的选区不影响跟随');
}

// ── 流式输出时正文可以边划边复制：增量必须就地改 DOM，不能整棵重建 ──
{
  // 最小 DOM 桩：只实现 morphChildren 用到的那几个接口，够验证"节点是不是同一个"。
  class FakeNode {
    attrs = new Map<string, string>();
    constructor(
      readonly nodeType: number, readonly tagName: string,
      public nodeValue: string | null, readonly childNodes: FakeNode[],
    ) {}
    get attributes() { return Array.from(this.attrs, ([name, value]) => ({ name, value })); }
    getAttribute(name: string) { return this.attrs.get(name) ?? null; }
    setAttribute(name: string, value: string) { this.attrs.set(name, value); }
    removeAttribute(name: string) { this.attrs.delete(name); }
    hasAttribute(name: string) { return this.attrs.has(name); }
    appendChild(child: FakeNode) { this.childNodes.push(child); return child; }
    removeChild(child: FakeNode) { this.childNodes.splice(this.childNodes.indexOf(child), 1); return child; }
    replaceChild(next: FakeNode, prev: FakeNode) { this.childNodes[this.childNodes.indexOf(prev)] = next; return prev; }
  }
  const text = (value: string) => new FakeNode(3, '', value, []);
  const el = (tag: string, ...children: FakeNode[]) => new FakeNode(1, tag, null, children);
  const morph = (target: FakeNode, next: FakeNode) => morphChildren(target as never, next as never);

  const kept = text('你好');
  const paragraph = el('P', kept);
  const container = el('DIV', paragraph);
  morph(container, el('DIV', el('P', text('你好，世界')), el('P', text('第二段'))));
  assert.equal(container.childNodes[0], paragraph, '整棵重建会冲掉选区');
  assert.equal(paragraph.childNodes[0], kept, '同一个文本节点，选区偏移才继续有效');
  assert.equal(kept.nodeValue, '你好，世界');
  assert.equal(container.childNodes.length, 2);

  // 引用角标的挂载点由 React portal 管，新 HTML 里是空壳，不许覆盖其子树。
  const badge = el('B', text('角标'));
  const mount = (...children: FakeNode[]) => {
    const span = el('SPAN', ...children);
    span.setAttribute('data-jxcit', '0');
    return span;
  };
  const host = el('DIV', mount(badge));
  morph(host, el('DIV', mount()));
  assert.equal(host.childNodes[0].childNodes[0], badge);

  morph(container, el('DIV', el('UL', text('y'))));
  assert.deepEqual(container.childNodes.map((node) => node.tagName), ['UL'], '结构真的变了时照常替换');
}

// ── 连点「编辑站点」堆出一串同名空会话 ──
{
  const messages: ChatMessage[] = [{ role: 'user', uid: 'm1', content: 'hi', ts: 1 }];
  const site = { siteChat: true, projectId: 'p1' };
  const empty = [makeChat('empty-old', { ...site, updatedAt: 100 }), makeChat('empty-new', { ...site, updatedAt: 500 })];
  const others = [
    makeChat('other-project', { ...site, projectId: 'p2', updatedAt: 900, messages }),
    makeChat('not-a-site', { projectId: 'p1', updatedAt: 900, messages }),
  ];
  assert.equal(pickSiteEditChat([...others, ...empty, makeChat('talked', { ...site, updatedAt: 200, messages })], 'p1')?.id, 'talked');
  assert.equal(pickSiteEditChat([...others, ...empty], 'p1')?.id, 'empty-new', '空会话也要复用');
  assert.equal(pickSiteEditChat([...others, ...empty], 'p-none'), undefined);
}

// ── 中断后回到会话，计划预览卡又长出「确认执行」按钮 ──
{
  const plan = (uid: string, planData: object) => ({
    role: 'assistant', uid, content: '', ts: 1,
    segments: [{ type: 'plan', planData: { planId: 'plan_1', title: 'T', steps: [], ...planData } }],
  }) as ChatMessage;
  const planOf = (message: ChatMessage) => message.segments?.[0].planData;
  const preview = plan('m1', { mode: 'preview' });
  const [resolved, executed] = markResolvedPlanPreviews([preview, plan('m2', { mode: 'complete', cancelled: true })]);
  assert.equal(planOf(resolved)?.decided, 'confirmed');
  assert.equal(planOf(executed)?.cancelled, true, '卡片不会再渲染成「执行中」');
  assert.equal(planOf(markResolvedPlanPreviews([preview])[0])?.decided, undefined, '没执行过的保持可决策');
}

// ── 已删除项目的绑定被另一个窗口"复活"，新对话挂在不存在的项目下 ──
{
  installDomGlobals();
  const { mergeChatStores, registerUnboundProject } = await import('../src/storage');
  registerUnboundProject('user_1', 'deleted');
  const memory = storeOf(makeChat('c1', { projectId: 'deleted', projectName: '已删除的项目' }), makeChat('c2', { projectId: 'p2' }));
  const merged = mergeChatStores(memory, storeOf(makeChat('c1')));
  assert.equal(merged.chats.c1.projectId, undefined);
  assert.equal(merged.chats.c1.projectName, undefined);
  assert.equal(merged.chats.c2.projectId, 'p2', '在用项目的绑定照常保留');
}

// 站点规则由后端按标志注入（发送见 test-attachment-send.tsx）；/init 那一轮走项目初始化，不带站点规则。
assert.equal(resolveSiteModeActive({ siteChat: true }, '做个公司官网'), true);
assert.equal(resolveSiteModeActive({ siteChat: false }, '做个公司官网'), false);
assert.equal(resolveSiteModeActive({ siteChat: true }, ' /初始化指令 '), false);

// A child terminal event settles its card and unfinished nested tools.
{
  const step = (toolId: string, status: 'running' | 'success') => ({ kind: 'tool' as const, toolId, status });
  const card: ToolCall = { id: 'child', name: 'call_subagent', status: 'running', subSteps: [step('nested', 'running'), step('done', 'success')] };
  const settled = finishSubagentToolCall(card, 'interrupted');
  assert.deepEqual([settled, ...settled.subSteps!].map(({ status }) => status), ['interrupted', 'interrupted', 'success']);
}

// 删除当前会话后不能落到定时任务会话上：它的地址在「定时任务」下面，会把用户带离对话页。
{
  const store = storeOf(makeChat('run', { automationRun: true }), makeChat('owned', { automationTaskId: 't1' }), makeChat('ordinary'), makeChat('older'));
  assert.equal(firstOrdinaryChatId(store), 'ordinary');
  assert.equal(firstOrdinaryChatId(store, 'ordinary'), 'older');
  assert.equal(firstOrdinaryChatId({ ...store, order: ['run'] }), undefined);
}

console.log('ui regression checks OK');

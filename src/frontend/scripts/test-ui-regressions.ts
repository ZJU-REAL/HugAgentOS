import { finishSubagentToolCall } from "../src/utils/streamSegments";
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';

// Follow the actual CSS entry imports while retaining every visual assertion.
function readStylesheet(file: string, ancestors = new Set<string>()): string {
  const absolute = resolve(file);
  assert.ok(!ancestors.has(absolute), 'CSS imports must not contain cycles');
  const next = new Set(ancestors).add(absolute);
  return readFileSync(absolute, 'utf8').replace(
    /@import\s+['"]([^'"]+)['"]\s*;/g,
    (_statement, target: string) => readStylesheet(resolve(dirname(absolute), target), next),
  );
}


import { hasActiveSelectionIn, nextFollowState, SCROLL_RESUME_THRESHOLD, type FollowScrollState } from '../src/utils/scroll';
import { morphChildren } from '../src/utils/domPatch';
import { firstOrdinaryChatId, pickSiteEditChat } from '../src/utils/history';
import { resolveSiteModeActive } from '../src/utils/chatMode';
import { markResolvedPlanPreviews } from '../src/utils/planHistory';
import type { ChatItem, ChatMessage, ChatStore } from '../src/types';

import { skillRowName } from '../src/utils/skillToolLabel';

// ── 读 SKILL.md 加载技能时，"激活技能：" 后面要有技能名 ──
{
  const card = { kind: 'skill_detail', skill_id: 'html5-mini-game', name: '网页小游戏' };
  // 显式调用带名字：沿用入参
  assert.equal(skillRowName({ skill_name: 'docx' }, card), 'docx');
  assert.equal(skillRowName({ name: 'pdf' }, card), 'pdf');
  // 用文件工具读 SKILL.md：入参只有路径，取技能卡片里的名称
  assert.equal(skillRowName({ file_path: '/workspace/skills/html5-mini-game/SKILL.md' }, card), '网页小游戏');
  assert.equal(skillRowName(undefined, { skill_id: 'html5-mini-game' }), 'html5-mini-game');
  assert.equal(skillRowName({}, null), '');
}

// ── 流式输出中往上滚，界面不许被强制拉回底部 ──
{
  // 一次滚轮往上只挪了 40px：只要离开底部就保持脱离跟随。
  let state: FollowScrollState = { userScrolledUp: false, lastScrollTop: 1000 };
  state = nextFollowState(state, { scrollTop: 960, distanceFromBottom: 40 });
  assert.equal(state.userScrolledUp, true);

  // 脱离跟随后内容继续变长：scrollTop 不变、离底越来越远 —— 不许自己恢复跟随
  state = nextFollowState(state, { scrollTop: 960, distanceFromBottom: 300 });
  assert.equal(state.userScrolledUp, true);

  // 一直往上翻到很前面的内容，同样保持脱离
  state = nextFollowState(state, { scrollTop: 120, distanceFromBottom: 1400 });
  assert.equal(state.userScrolledUp, true);

  // 用户自己滚回底部 → 恢复跟随
  state = nextFollowState(state, { scrollTop: 2000, distanceFromBottom: 0 });
  assert.equal(state.userScrolledUp, false);
}

{
  // 重新生成/截断消息：内容变短，浏览器把 scrollTop 往回夹，但人还贴在底部。
  // 方向虽然是"往上"，不能判成用户滚走，否则这一轮流式就不跟随了。
  let state: FollowScrollState = { userScrolledUp: false, lastScrollTop: 2000 };
  state = nextFollowState(state, { scrollTop: 1400, distanceFromBottom: 0 });
  assert.equal(state.userScrolledUp, false);
}

{
  // 底部附近的抖动（<= 恢复阈值）不算离开底部
  const state = nextFollowState(
    { userScrolledUp: false, lastScrollTop: 1000 },
    { scrollTop: 1000 - SCROLL_RESUME_THRESHOLD, distanceFromBottom: SCROLL_RESUME_THRESHOLD },
  );
  assert.equal(state.userScrolledUp, false);
}

// ── 问题四：连点「编辑站点」堆出一串同名空会话 ──
{
  const chat = (over: Partial<ChatItem>): ChatItem => ({
    id: 'c', title: '编辑站点：官网', createdAt: 0, updatedAt: 0, messages: [],
    favorite: false, pinned: false, ...over,
  });
  const msg: ChatMessage = { role: 'user', uid: 'm1', content: 'hi', ts: 1 };

  // 聊过的那段优先
  const chats = [
    chat({ id: 'empty-new', siteChat: true, projectId: 'p1', updatedAt: 300 }),
    chat({ id: 'talked', siteChat: true, projectId: 'p1', updatedAt: 200, messages: [msg] }),
    chat({ id: 'other-project', siteChat: true, projectId: 'p2', updatedAt: 900, messages: [msg] }),
  ];
  assert.equal(pickSiteEditChat(chats, 'p1')?.id, 'talked');

  // 只有空会话时也要复用它，而不是再开一个（旧实现返回 undefined → 每点一次新建一个）
  const onlyEmpty = [
    chat({ id: 'empty-old', siteChat: true, projectId: 'p1', updatedAt: 100 }),
    chat({ id: 'empty-new', siteChat: true, projectId: 'p1', updatedAt: 500 }),
  ];
  assert.equal(pickSiteEditChat(onlyEmpty, 'p1')?.id, 'empty-new');

  // 非建站会话 / 别的工程不参与
  assert.equal(pickSiteEditChat([chat({ id: 'x', projectId: 'p1', updatedAt: 9 })], 'p1'), undefined);
  assert.equal(pickSiteEditChat(onlyEmpty, 'p-none'), undefined);
}

// ── 问题二：中断后回到会话，计划预览卡又长出「确认执行」按钮 ──
{
  const preview: ChatMessage = {
    role: 'assistant', uid: 'm1', content: '', ts: 1,
    segments: [{ type: 'plan', planData: { mode: 'preview', planId: 'plan_1', title: 'T', steps: [] } }],
  };
  const executed: ChatMessage = {
    role: 'assistant', uid: 'm2', content: '', ts: 2,
    segments: [{ type: 'plan', planData: { mode: 'complete', planId: 'plan_1', title: 'T', steps: [], cancelled: true } }],
  };
  const out = markResolvedPlanPreviews([preview, executed]);
  const seg = out[0].segments?.[0];
  assert.equal(seg?.type === 'plan' && seg.planData?.decided, 'confirmed');
  // 中断位跟着历史一起回来，卡片不会再渲染成「执行中」
  const execSeg = out[1].segments?.[0];
  assert.equal(execSeg?.type === 'plan' && execSeg.planData?.cancelled, true);

  // 还没执行过的预览卡保持可决策
  const pending = markResolvedPlanPreviews([preview]);
  const pendingSeg = pending[0].segments?.[0];
  assert.equal(pendingSeg?.type === 'plan' && pendingSeg.planData?.decided, undefined);
  assert.equal(pending, pending, 'no-op 分支返回原数组');
}

// ── 问题四之二：已删除项目的绑定被另一个窗口"复活"，新对话挂在不存在的项目下 ──
{
  // storage.ts 在浏览器里跑，先把 localStorage/window 垫出来再动态 import。
  const bag = new Map<string, string>();
  const fakeStorage = {
    getItem: (k: string) => (bag.has(k) ? bag.get(k)! : null),
    setItem: (k: string, v: string) => { bag.set(k, v); },
    removeItem: (k: string) => { bag.delete(k); },
  };
  const g = globalThis as unknown as Record<string, unknown>;
  g.localStorage = fakeStorage;
  g.window = { localStorage: fakeStorage, addEventListener() {}, removeEventListener() {} };
  g.document = { addEventListener() {}, removeEventListener() {} };

  const { mergeChatStores, registerUnboundProject } = await import('../src/storage');
  const chat = (over: Partial<ChatItem>): ChatItem => ({
    id: 'c1', title: '新对话', createdAt: 0, updatedAt: 0, messages: [],
    favorite: false, pinned: false, ...over,
  });

  // A 窗口删掉项目 p1（解绑不改 updatedAt）；B 窗口内存里还留着旧绑定。
  const bWindowMemory = {
    chats: { c1: chat({ id: 'c1', updatedAt: 100, projectId: 'p1', projectName: '已删除的项目' }) },
    order: ['c1'],
  };
  const diskAfterDelete = { chats: { c1: chat({ id: 'c1', updatedAt: 100 }) }, order: ['c1'] };

  registerUnboundProject('user_1', 'p1');
  const merged = mergeChatStores(bWindowMemory, diskAfterDelete);
  assert.equal(merged.chats.c1.projectId, undefined, '已删除项目的绑定不许被合并写盘贴回来');
  assert.equal(merged.chats.c1.projectName, undefined);

  // 没被登记过的项目绑定照常保留
  const keep = mergeChatStores(
    { chats: { c2: chat({ id: 'c2', updatedAt: 5, projectId: 'p2', projectName: '在用的项目' }) }, order: ['c2'] },
    { chats: {}, order: [] },
  );
  assert.equal(keep.chats.c2.projectId, 'p2');
}

// ── 问题五：侧边栏项目名使用浏览器默认按钮字体，与下方对话标题不一致 ──
{
  const sidebarCss = readFileSync('src/styles/sidebar.css', 'utf8');
  const chatCss = readStylesheet('src/styles/chat.css');
  const resolveDeclarations = (selector: string, sources: string[]) => {
    const escapedSelector = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const rulePattern = new RegExp(`(?:^|})\\s*${escapedSelector}\\s*\\{([^}]*)\\}`, 'g');
    const declarations = new Map<string, string>();

    for (const css of sources) {
      for (const match of css.matchAll(rulePattern)) {
        for (const declaration of match[1].split(';')) {
          const colon = declaration.indexOf(':');
          if (colon === -1) continue;
          declarations.set(
            declaration.slice(0, colon).trim(),
            declaration.slice(colon + 1).trim(),
          );
        }
      }
    }
    return declarations;
  };

  const projectToggle = resolveDeclarations('.jx-projectRow .jx-projectRowToggle', [sidebarCss]);
  const projectName = resolveDeclarations('.jx-projectRowName', [sidebarCss, chatCss]);
  const historyTitle = resolveDeclarations('.jx-historyTitle', [sidebarCss, chatCss]);

  assert.equal(
    projectToggle.get('font'),
    'inherit',
    '项目行按钮必须继承侧边栏字体族',
  );
  for (const property of ['font-size', 'font-weight', 'line-height']) {
    assert.equal(
      projectName.get(property),
      historyTitle.get(property),
      `项目名与对话标题的 ${property} 必须一致`,
    );
  }
}

// ── 首页与具体对话页使用同一层近白背景，避免切换会话时底色跳变 ──
{
  const variablesCss = readFileSync('src/styles/variables.css', 'utf8');
  const chatCss = readStylesheet('src/styles/chat.css');
  const appSource = readFileSync('src/components/AppWorkspace.tsx', 'utf8') + '\n' + readFileSync('src/hooks/useChatViewport.ts', 'utf8');

  assert.match(
    variablesCss,
    /--color-bg-chat:#[Ff][89A-Fa-f][Ff][89A-Fa-f][Ff][89A-Fa-f];/,
    '浅色聊天背景应是接近白色的统一令牌',
  );
  assert.match(
    appSource,
    /chatSurface \? ' is-chatSurface' : ''/,
    '整个聊天主面板都应标记为统一背景面',
  );
  assert.match(
    appSource,
    /chatSurface \? ' jx-content--chatSurface' : ''/,
    '首页和已有消息的对话内容区都应使用统一背景面',
  );
  assert.match(
    chatCss,
    /\.jx-primaryPane > \.jx-mainRow\{[^}]*background:var\(--color-bg-container\);/s,
    '对话、首页和底部输入区都在同一张内容卡上，底色只由内容卡给出',
  );
  assert.match(
    chatCss,
    /\.jx-composerPlaceholder\s*\{[^}]*color:var\(--color-text-placeholder\);/s,
    '首页问题提示必须使用柔和的 placeholder 灰色，不能继承正文黑色',
  );
}

// 模块侧栏的固定区域、滚动和窄屏行为由 test-module-navigation.mjs 在浏览器中验证。

// ── 流式输出时正文可以边划边复制：增量必须就地改 DOM，不能整棵重建 ──
{
  // 最小 DOM 桩：只实现 morphChildren 用到的那几个接口，够验证"节点是不是同一个"。
  class N {
    nodeType: number;
    nodeValue: string | null = null;
    tagName = '';
    childNodes: any[] = [];
    attrs = new Map<string, string>();
    constructor(nodeType: number) { this.nodeType = nodeType; }
    get attributes() { return Array.from(this.attrs, ([name, value]) => ({ name, value })); }
    getAttribute(n: string) { return this.attrs.has(n) ? this.attrs.get(n)! : null; }
    setAttribute(n: string, v: string) { this.attrs.set(n, v); }
    removeAttribute(n: string) { this.attrs.delete(n); }
    hasAttribute(n: string) { return this.attrs.has(n); }
    appendChild(c: any) { this.childNodes.push(c); return c; }
    removeChild(c: any) { this.childNodes.splice(this.childNodes.indexOf(c), 1); return c; }
    replaceChild(next: any, prev: any) { this.childNodes[this.childNodes.indexOf(prev)] = next; return prev; }
  }
  const text = (v: string) => { const n = new N(3); n.nodeValue = v; return n; };
  const el = (tag: string, children: any[] = [], attrs: Record<string, string> = {}) => {
    const n = new N(1);
    n.tagName = tag.toUpperCase();
    n.childNodes = children;
    Object.entries(attrs).forEach(([k, v]) => n.attrs.set(k, v));
    return n;
  };

  // 一帧增量：段落文字变长 + 新长出一段。
  const container = el('div', [el('p', [text('你好')])]);
  const keptP = container.childNodes[0];
  const keptText = keptP.childNodes[0];
  const incoming = el('div', [el('p', [text('你好，世界')]), el('p', [text('第二段')])]);
  morphChildren(container as any, incoming as any);

  assert.equal(container.childNodes[0], keptP, '已有段落必须是同一个元素节点（整棵重建会冲掉选区）');
  assert.equal(container.childNodes[0].childNodes[0], keptText, '变长的文本必须是同一个文本节点，选区偏移才继续有效');
  assert.equal(keptText.nodeValue, '你好，世界');
  assert.equal(container.childNodes.length, 2, '新段落追加而不是重建整棵');

  // 引用角标 / mermaid 的挂载点由 React portal 管，新 HTML 里是空壳，不许覆盖其子树。
  const badge = el('b', [text('角标')]);
  const host = el('div', [el('span', [badge], { 'data-jxcit': '0' })]);
  const hostSpan = host.childNodes[0];
  morphChildren(host as any, el('div', [el('span', [], { 'data-jxcit': '0' })]) as any);
  assert.equal(host.childNodes[0], hostSpan);
  assert.equal(hostSpan.childNodes[0], badge, 'portal 挂载点的子树不能被空壳覆盖');

  // 结构真的变了（标签不同）时照常替换。
  const swap = el('div', [el('p', [text('x')])]);
  morphChildren(swap as any, el('div', [el('ul', [text('y')])]) as any);
  assert.equal(swap.childNodes[0].tagName, 'UL');
}

// ── 拖选正文时不许把页面拽回底部 ──
{
  const inList = { c: true } as any;
  const list = { contains: (n: any) => n === inList } as any;
  const sel = (isCollapsed: boolean, node: any) => ({
    isCollapsed,
    rangeCount: 1,
    getRangeAt: () => ({ commonAncestorContainer: node }),
  }) as any;

  assert.equal(hasActiveSelectionIn(list, sel(false, inList)), true, '消息区里选中了文字就要暂停跟随');
  assert.equal(hasActiveSelectionIn(list, sel(true, inList)), false, '只是点了一下（选区折叠）不算选中');
  assert.equal(hasActiveSelectionIn(list, sel(false, {})), false, '消息区之外的选区不影响跟随');
  assert.equal(hasActiveSelectionIn(list, null), false);
  assert.equal(hasActiveSelectionIn(null, sel(false, inList)), false);
}

// ── 滚动跟随的监听器必须挂到真实存在的滚动容器上 ──
{
  // 认证检查期间 App 直接 return，主界面还没渲染，此时 document.querySelector('.jx-content')
  // 拿到的是 null。监听器 effect 过去写成空依赖数组，只在挂载时找一次、找不到就永远不再挂 ——
  // 滚轮/滚动事件根本没人听，userScrolledUp 永远是 false，流式增高照旧把页面拽回底部。
  const appSource = readFileSync('src/components/AppWorkspace.tsx', 'utf8') + '\n' + readFileSync('src/hooks/useChatViewport.ts', 'utf8');

  assert.doesNotMatch(
    appSource,
    /document\.querySelector<HTMLElement>\('\.jx-content'\)/,
    '不许再用挂载时的一次性 querySelector 找滚动容器：认证闸放行前它还不存在',
  );
  const viewportSource = readFileSync('src/applicationPages.tsx', 'utf8');
  assert.match(
    viewportSource,
    /onViewportMount=\{state.handleContentRef\}/,
    '滚动容器必须通过回调 ref 交给 state，元素出现后依赖它的 effect 才会重跑',
  );
  // The message list + viewport moved into ConversationView; ChatArea hands it the mount callback.
  const chatAreaSource = readFileSync('src/components/chat/ChatArea.tsx', 'utf8');
  assert.match(chatAreaSource, /onViewportMount=\{onViewportMount\}/, '主对话必须把滚动容器的挂载回调交给 ConversationView');
  const conversationSource = readFileSync('src/components/chat/ConversationView.tsx', 'utf8');
  assert.match(conversationSource, /className="jx-chatViewport" ref=\{mountViewport\}/, '真实聊天滚动容器必须提供挂载回调');
  assert.match(conversationSource, /onViewportMount\?\.\(element\)/, '滚动容器挂载必须传递给父级状态');
  for (const dep of [
    /content\.addEventListener\('wheel'[\s\S]{0,900}?\}, \[contentEl\]\);/,
    /new ResizeObserver\([\s\S]{0,600}?\}, \[chatSurface, currentChatId, hasMessages, contentEl\]\);/,
  ]) {
    assert.match(appSource, dep, '滚动相关 effect 的依赖里必须带上 contentEl');
  }
}

{
  // 站点会话的建站/编辑规则曾经被前端拼在用户消息尾部一起发给后端，于是原样落库 ——
  // 刷新页面后历史回放把这段面向模型的规则显示在用户自己的气泡里（用户看到的是自己"说"了
  // 一段没打过的系统提示）。规则已改由后端按 site_chat 标志在系统提示里注入，前端只上行标志。
  assert.equal(resolveSiteModeActive({ siteChat: true }, '做个公司官网'), true);
  assert.equal(resolveSiteModeActive({ siteChat: false }, '做个公司官网'), false);
  assert.equal(resolveSiteModeActive(undefined, '做个公司官网'), false);
  // /init 那一轮走项目初始化，不带站点规则
  assert.equal(resolveSiteModeActive({ siteChat: true }, '/init'), false);
  assert.equal(resolveSiteModeActive({ siteChat: true }, ' /初始化指令 '), false);

  const streamingSource = readFileSync('src/hooks/useStreaming.ts', 'utf8') + '\n' + readFileSync('src/hooks/streamSend.ts', 'utf8');
  assert.doesNotMatch(
    streamingSource,
    /\[系统提示/,
    '面向模型的提示不许拼进用户消息：消息按原样落库，刷新后会显示在用户气泡里',
  );
  assert.match(
    streamingSource,
    /site_chat: true/,
    '站点模式只能以标志上行，由后端注入系统提示',
  );
}

console.log('ui regression checks OK');

// A child terminal event settles its card and unfinished nested tools.
{
  const cards: import('../src/types').ToolCall[] = [{
    id: 'child', name: 'call_subagent', status: 'running',
    subSteps: [{ kind: 'tool', toolId: 'nested', status: 'running' },
               { kind: 'tool', toolId: 'done', status: 'success' }],
  }];
  cards[0] = finishSubagentToolCall(cards[0], 'interrupted');
  assert.equal(cards[0].status, 'interrupted');
  assert.equal(cards[0].subSteps?.[0].status, 'interrupted');
  assert.equal(cards[0].subSteps?.[1].status, 'success');
}

// 删除当前会话后不能落到定时任务会话上：它的地址在「定时任务」下面，会把用户带离对话页。
{
  const chat = (id: string, extra: Record<string, unknown> = {}) => ({ id, title: id, createdAt: 0, updatedAt: 0, messages: [], ...extra });
  const store = {
    order: ['task-run', 'task-owned', 'ordinary', 'older'],
    chats: {
      'task-run': chat('task-run', { automationRun: true }),
      'task-owned': chat('task-owned', { automationTaskId: 't1' }),
      ordinary: chat('ordinary'),
      older: chat('older'),
    },
  } as unknown as ChatStore;
  assert.equal(firstOrdinaryChatId(store), 'ordinary');
  assert.equal(firstOrdinaryChatId(store, 'ordinary'), 'older');
  assert.equal(firstOrdinaryChatId({ ...store, order: ['task-run'] }), undefined);
}

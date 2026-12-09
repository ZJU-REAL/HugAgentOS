import type { Catalog, ChatMessage, ChatStore } from './types';
import { newMessageUid } from './utils/messageIdentity';

export const STORAGE_KEY = 'hugagent_ui_chat_history_v2';

export const defaultCatalog: Catalog = {
  skills: [],
  agents: [],
  mcp: [],
  kb: [],
};

/** Debounce window for chat-store writes. Streaming pumps `updateStore` dozens
 *  of times per second; serializing the full chat tree synchronously each
 *  time blocks the main thread. We coalesce into one write per window. */
const SAVE_DEBOUNCE_MS = 800;

/** 流式输出期间的写盘间隔。合并写要把磁盘上整棵聊天树 `JSON.parse` 回来、
 *  合并、再整棵 `JSON.stringify` 出去 —— 正文越长越贵，边流边每 0.8 秒来一次
 *  会和正文渲染抢同一条主线程，长回答时两边一起把标签页拖垮。流式期间拉宽到
 *  4 秒；流结束、切标签、关页面都会立刻 flush，不会少存内容。 */
const SAVE_DEBOUNCE_STREAMING_MS = 4000;

let pendingSaveTimer: number | null = null;
let pendingSavePayload: { userId: string; store: ChatStore } | null = null;

/** Append the user id to a base key so different accounts on the same browser
 *  don't share localStorage entries. Returns null when there is no user yet —
 *  callers must skip read/write in that case. */
export function userScopedKey(base: string, userId: string | null | undefined): string | null {
  if (!userId) return null;
  return `${base}:${userId}`;
}

/** Set once the legacy keys below are gone; current builds never write them again. */
const LEGACY_KEYS_PURGED = 'hugagent_legacy_keys_purged_v1';

/** One-time cleanup of the pre-userscoped global keys. Safe to call repeatedly: after the first
 *  successful run a marker skips the full local/sessionStorage scan on every later hydrate. */
export function purgeLegacyUnscopedKeys() {
  if (typeof window === 'undefined') return;
  try { if (window.localStorage.getItem(LEGACY_KEYS_PURGED)) return; } catch { /* storage 不可用：照常清理 */ }
  const legacyKeys = [
    STORAGE_KEY,
    'hugagent_pending_scroll_message_ts',
    'hugagent_share_records_cache',
    'hugagent_automation_sidebar_prefs_v1',
    // 账号级配置改由数据库供给，浏览器里不再留副本
    'hugagent_memory_enabled',
    'hugagent_memory_write_enabled',
    'hugagent_ontology_enabled',
  ];
  for (const k of legacyKeys) {
    try { window.localStorage.removeItem(k); } catch { /* ignore */ }
  }
  // 「当前开着哪段会话 / 停在哪个面板」已经交给地址栏，这两个按用户分键的指针作废。
  purgeByPrefix(['hugagent_current_chat_id', 'hugagent_active_panel']);
  try { window.localStorage.setItem(LEGACY_KEYS_PURGED, '1'); } catch { /* ignore */ }
}

/** 按前缀清理。这两个键是按用户分开存的（`<key>:<userId>`），同一浏览器上登录过的
 *  每个账号都留了一份，所以只能扫而不能按固定键删。 */
function purgeByPrefix(prefixes: string[]) {
  for (const store of [window.localStorage, window.sessionStorage]) {
    try {
      for (const key of Object.keys(store)) {
        if (prefixes.some((p) => key === p || key.startsWith(`${p}:`))) store.removeItem(key);
      }
    } catch { /* storage 不可用 */ }
  }
}

export function loadChatStore(userId: string | null | undefined): ChatStore {
  const key = userScopedKey(STORAGE_KEY, userId);
  if (!key) return { chats: {}, order: [] };
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return { chats: {}, order: [] };
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return { chats: {}, order: [] };
    loadUnboundProjectIds(userId);
    return adoptMessageIdentity(stripUnboundProjects({
      chats: parsed.chats || {},
      order: parsed.order || [],
    }));
  } catch {
    return { chats: {}, order: [] };
  }
}

/** 旧版本写进 localStorage 的消息没有 uid（那时拿时间戳当身份）。读盘时补齐，
 *  之后内存里的每条消息都必然带身份。已落库的按后端主键补，未落库的现发一个。 */
function adoptMessageIdentity(store: ChatStore): ChatStore {
  let mutated = false;
  const chats: ChatStore['chats'] = {};
  for (const [chatId, chat] of Object.entries(store.chats || {})) {
    const messages: ChatMessage[] = chat?.messages || [];
    if (messages.every((m) => !!m.uid)) {
      chats[chatId] = chat;
      continue;
    }
    mutated = true;
    chats[chatId] = {
      ...chat,
      messages: messages.map((m) => (m.uid ? m : { ...m, uid: m.messageId || newMessageUid() })),
    };
  }
  return mutated ? { ...store, chats } : store;
}

/** Strip `toolCall.output` from every message before persisting to
 *  localStorage. The full output lives in the backend `ChatMessage.tool_calls`
 *  JSONB column; on refresh / chat switch, `useChatInit`'s lazy-load (gated
 *  by `loadedMsgIds`) calls `/v1/chats/{cid}/messages` and overwrites the
 *  in-memory messages with the complete payload, restoring `output`.
 *
 *  Persisting `output` here would balloon localStorage with multi-MB tool
 *  results (evaluation reports / batch outputs / knowledge-base retrieval), force synchronous
 *  multi-MB `JSON.stringify` on every save, and—on 4GB-RAM machines—stall
 *  the main thread long enough to crash the tab.
 *
 *  This rebuilds the affected branches as fresh objects; the original
 *  in-memory store is untouched, so the active session keeps its full
 *  `output` references for rendering. */
function trimForPersistence(store: ChatStore): ChatStore {
  let storeMutated = false;
  const nextChats: ChatStore['chats'] = {};
  for (const [chatId, chat] of Object.entries(store.chats || {})) {
    const trimmed = trimChatForPersistence(chat);
    if (trimmed !== chat) storeMutated = true;
    nextChats[chatId] = trimmed;
  }
  return storeMutated ? { ...store, chats: nextChats } : store;
}

type PersistedChat = ChatStore['chats'][string];

/** Chat records are immutable: a chat object that did not change since the last
 *  save reuses its trimmed copy and its serialized JSON instead of redoing both. */
const trimmedChatCache = new WeakMap<PersistedChat, PersistedChat>();
const chatJsonCache = new WeakMap<PersistedChat, string | null>();

function trimChatForPersistence(chat: PersistedChat): PersistedChat {
  if (!chat || typeof chat !== 'object') return chat;
  const cached = trimmedChatCache.get(chat);
  if (cached) return cached;
  let chatMutated = false;
  const sourceMessages: ChatMessage[] = chat.messages || [];
  const messages: ChatMessage[] = sourceMessages.map((m) => {
    if (!Array.isArray(m.toolCalls) || m.toolCalls.length === 0) return m;
    let toolMutated = false;
    const toolCalls = m.toolCalls.map((tc) => {
      if (tc?.output === undefined) return tc;
      toolMutated = true;
      // Setting to undefined causes JSON.stringify to omit the key entirely,
      // matching the shape the loader expects (output as optional `any`).
      return { ...tc, output: undefined };
    });
    if (!toolMutated) return m;
    chatMutated = true;
    return { ...m, toolCalls };
  });
  const trimmed = chatMutated ? { ...chat, messages } : chat;
  trimmedChatCache.set(chat, trimmed);
  // The trimmed copy is what gets serialized; let it share the cache entry.
  if (trimmed !== chat) trimmedChatCache.set(trimmed, trimmed);
  return trimmed;
}

/** Serialized chat (already trimmed), cached per chat object; null = not serializable. */
function chatJson(chat: PersistedChat): string | null {
  const cached = chatJsonCache.get(chat);
  if (cached !== undefined) return cached;
  let json: string | null;
  try { json = JSON.stringify(chat) ?? null; } catch { json = null; }
  chatJsonCache.set(chat, json);
  return json;
}

/** Same on-disk shape as `JSON.stringify({ chats, order })`, assembled from the
 *  per-chat cache so only chats that changed are stringified again. */
function serializeChatStore(store: ChatStore): string {
  const parts: string[] = [];
  for (const [id, chat] of Object.entries(store.chats || {})) {
    if (chat === undefined) continue;
    const json = chatJson(chat);
    if (json === null) continue;
    parts.push(`${JSON.stringify(id)}:${json}`);
  }
  return `{"chats":{${parts.join(',')}},"order":${JSON.stringify(store.order || [])}}`;
}

/** 本标签页本会话里删除过的 chat id：合并写盘时不许它们从磁盘"复活"。 */
const sessionDeletedChatIds = new Set<string>();

export function registerDeletedChatId(id: string) {
  sessionDeletedChatIds.add(id);
}

export function wasChatDeletedThisSession(id: string): boolean {
  return sessionDeletedChatIds.has(id);
}

/** 已删除项目的 id。落 localStorage（按账号隔离）而不是只放内存：
 *  合并写盘是按 chat 的 updatedAt 取新者，而"解绑项目"并不改 updatedAt ——
 *  A 窗口删了项目、把 chat 的 projectId 摘掉写回磁盘后，还留着旧绑定的 B 窗口
 *  一写盘就按 updatedAt 平手把绑定又贴了回去。侧边栏于是拿 chat.projectName
 *  兜底造出一个"已删除项目"的分组，新对话就挂在一个并不存在的项目下。
 *  记成跨窗口可见的黑名单后，任何一侧合并时都会把这些绑定清干净。 */
const UNBOUND_PROJECTS_KEY = 'hugagent_ui_unbound_projects_v1';
const UNBOUND_PROJECTS_MAX = 200;
// 只保留"当前账号"的那一份：换账号时整体丢弃，别把 A 的已删项目带到 B 的会话上。
let unboundProjectOwner: string | null = null;
let unboundProjectIds = new Set<string>();

function unboundProjectsKey(userId: string | null | undefined): string | null {
  return userScopedKey(UNBOUND_PROJECTS_KEY, userId);
}

/** 载入该账号已登记的已删除项目（含其他窗口写入的）。 */
export function loadUnboundProjectIds(userId: string | null | undefined): Set<string> {
  const owner = userId || null;
  if (owner !== unboundProjectOwner) {
    unboundProjectOwner = owner;
    unboundProjectIds = new Set<string>();
  }
  const key = unboundProjectsKey(userId);
  if (!key || typeof window === 'undefined') return unboundProjectIds;
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : null;
    if (Array.isArray(parsed)) for (const id of parsed) if (typeof id === 'string') unboundProjectIds.add(id);
  } catch { /* ignore */ }
  return unboundProjectIds;
}

/** 项目被删除时登记：本窗口立即生效，其他窗口下次合并/加载时生效。 */
export function registerUnboundProject(userId: string | null | undefined, projectId: string) {
  if (!projectId) return;
  loadUnboundProjectIds(userId).add(projectId);
  const key = unboundProjectsKey(userId);
  if (!key || typeof window === 'undefined') return;
  try {
    const next = [...unboundProjectIds].slice(-UNBOUND_PROJECTS_MAX);
    window.localStorage.setItem(key, JSON.stringify(next));
  } catch { /* ignore */ }
}

/** 把已删除项目的绑定从聊天树里摘掉（不改 updatedAt，避免侧边栏顺序跳动）。 */
function stripUnboundProjects(store: ChatStore): ChatStore {
  if (unboundProjectIds.size === 0) return store;
  let mutated = false;
  const chats: ChatStore['chats'] = {};
  for (const [id, chat] of Object.entries(store.chats || {})) {
    if (chat?.projectId && unboundProjectIds.has(chat.projectId)) {
      const next = { ...chat };
      delete next.projectId;
      delete next.projectName;
      chats[id] = next;
      mutated = true;
    } else {
      chats[id] = chat;
    }
  }
  return mutated ? { ...store, chats } : store;
}

/** 由 chatStore 注册：返回本标签页正在流式输出的 chat id 集合。
 *  合并写盘时这些会话一律以本内存版本为准（磁盘上可能是别的标签页的旧影子）。 */
let streamingIdsProvider: (() => Set<string>) | null = null;
export function setStreamingIdsProvider(fn: () => Set<string>) {
  streamingIdsProvider = fn;
}

/**
 * 按会话粒度合并两棵聊天树：同一 chat 取 updatedAt 较新者（相同时取 preferred 侧）。
 * 过去写盘是"整棵树全量覆盖"——两个标签页各持一份旧快照互相抹掉对方的新消息/
 * 新会话，切标签页（visibilitychange→flush）就稳定触发（问题17 串台的主因之一）。
 */
export function mergeChatStores(
  preferred: ChatStore,
  other: ChatStore,
  opts?: { preferAllIds?: Set<string> },
): ChatStore {
  const chats: ChatStore['chats'] = {};
  const ids = new Set([...Object.keys(preferred.chats || {}), ...Object.keys(other.chats || {})]);
  for (const id of ids) {
    if (sessionDeletedChatIds.has(id)) continue;
    const a = preferred.chats[id];
    const b = other.chats[id];
    if (!a) { chats[id] = b; continue; }
    if (!b) { chats[id] = a; continue; }
    if (opts?.preferAllIds?.has(id)) { chats[id] = a; continue; }
    chats[id] = (b.updatedAt || 0) > (a.updatedAt || 0) ? b : a;
  }
  // order 语义 ≈ 最近使用顺序；合并后按 updatedAt 降序重建，
  // 原 order 中未知的 id（已被删除/过滤）自然剔除。
  const order = Object.values(chats)
    .sort((x, y) => (y.updatedAt || 0) - (x.updatedAt || 0))
    .map((c) => c.id);
  return stripUnboundProjects({ chats, order });
}

/**
 * 聊天树允许占用的 localStorage 预算。
 *
 * 浏览器给**整个站点**的 localStorage 只有 5MB 左右，而这里存的是全部会话的正文。
 * 长对话 + 长回答几十轮就能把它顶满，后果有两个，都很难查：
 *   1. 本地聊天缓存从此**再也存不进去**（写入静默失败），刷新就掉最近的内容；
 *   2. 更糟的是**连累同源的其它写入**——主题、语言、界面偏好、模型选择这些
 *      小到几十字节的写入也会一起抛 QuotaExceededError。其中发生在 React
 *      渲染/副作用里的那一次，会被顶层错误边界接住，整页变成"页面显示遇到异常"。
 * 所以这里主动留出余量：超预算就按最久未用丢弃老会话。会话正文在后端有完整副本
 * （切回该会话时 useChatInit 会重新拉），本地这份只是加速缓存，丢了不丢数据。
 */
const PERSIST_BUDGET_BYTES = 3_500_000;

/** 把聊天树裁到预算之内：按 updatedAt 从旧到新丢会话，正在流式输出的会话不丢。 */
function capToBudget(store: ChatStore, budget: number, protectedIds: Set<string>): ChatStore {
  const entries = Object.values(store.chats || {});
  // 每个会话单独量一次尺寸，避免"删一个重新 stringify 一次"的平方级开销。
  const sized = entries.map((chat) => ({ chat, bytes: chatJson(chat)?.length ?? 0 }));
  let total = sized.reduce((n, item) => n + item.bytes, 0);
  if (total <= budget) return store;

  // 最久未用的排前面，优先丢；受保护的（正在输出）永远留下。
  const evictable = sized
    .filter((item) => !protectedIds.has(item.chat.id))
    .sort((a, b) => (a.chat.updatedAt || 0) - (b.chat.updatedAt || 0));

  const dropped = new Set<string>();
  for (const item of evictable) {
    if (total <= budget) break;
    // 至少留一个会话，否则刷新后侧边栏会整个空掉。
    if (entries.length - dropped.size <= 1) break;
    dropped.add(item.chat.id);
    total -= item.bytes;
  }
  if (dropped.size === 0) return store;

  const chats: ChatStore['chats'] = {};
  for (const [id, chat] of Object.entries(store.chats || {})) {
    if (!dropped.has(id)) chats[id] = chat;
  }
  return { chats, order: (store.order || []).filter((id) => !dropped.has(id)) };
}

/**
 * What this tab last wrote, per account. While no other tab has written the key
 * since (no `storage` event), the disk holds exactly this tree, so the merge can
 * use it directly instead of reading back and `JSON.parse`-ing megabytes.
 */
let lastPersisted: { userId: string; source: ChatStore; merged: ChatStore } | null = null;

function performSave(userId: string, store: ChatStore) {
  const key = userScopedKey(STORAGE_KEY, userId);
  if (!key) return;
  const known = lastPersisted?.userId === userId ? lastPersisted : null;
  // Nothing changed since the last write and no other tab wrote: skip it.
  if (known && known.source === store) return;
  try {
    // 合并写：先读磁盘上（可能来自其他标签页的）最新快照，按会话粒度合并后再写，
    // 本内存快照没动过的会话不会覆盖掉其他标签页刚写入的新内容。
    const disk = known ? known.merged : loadChatStore(userId);
    const merged = mergeChatStores(store, disk, {
      preferAllIds: streamingIdsProvider ? streamingIdsProvider() : undefined,
    });
    const protectedIds = streamingIdsProvider ? streamingIdsProvider() : new Set<string>();
    let payload = capToBudget(trimForPersistence(merged), PERSIST_BUDGET_BYTES, protectedIds);
    // 预算只是估算（不同浏览器算法不同），真撞上配额就再狠狠砍一轮重试，
    // 绝不能把上一份接近撑满的旧值原样留在那儿继续挡着别人写。
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        localStorage.setItem(key, serializeChatStore(payload));
        lastPersisted = { userId, source: store, merged: payload };
        return;
      } catch {
        payload = capToBudget(payload, PERSIST_BUDGET_BYTES >> (attempt + 2), protectedIds);
      }
    }
    lastPersisted = null;
  } catch {
    // localStorage 整体不可用（隐私模式等）——放弃本地缓存，不影响使用
    lastPersisted = null;
  }
}

type IdleWindow = Window & {
  requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
};

/** Coalesce high-frequency writes into one localStorage.setItem per debounce
 *  window, run when the main thread is idle. The latest payload always wins —
 *  older snapshots are dropped. */
export function saveChatStoreDebounced(userId: string | null | undefined, store: ChatStore) {
  if (!userId) return;
  pendingSavePayload = { userId, store };
  if (pendingSaveTimer != null) return;
  const streaming = !!streamingIdsProvider && streamingIdsProvider().size > 0;
  const timer: number = window.setTimeout(() => {
    const run = () => {
      // A flush in between already saved (and possibly a newer timer took over).
      if (pendingSaveTimer !== timer) return;
      pendingSaveTimer = null;
      const payload = pendingSavePayload;
      pendingSavePayload = null;
      if (payload) performSave(payload.userId, payload.store);
    };
    const idle = (window as IdleWindow).requestIdleCallback;
    // Keep pendingSaveTimer set until the idle run so flushChatStore still flushes.
    if (idle) idle.call(window, run, { timeout: 2000 });
    else run();
  }, streaming ? SAVE_DEBOUNCE_STREAMING_MS : SAVE_DEBOUNCE_MS);
  pendingSaveTimer = timer;
}

/** Force any queued debounced write to flush synchronously. Call before
 *  logout, user switch, or when the document is being hidden / unloaded. */
export function flushChatStore() {
  if (pendingSaveTimer != null) {
    clearTimeout(pendingSaveTimer);
    pendingSaveTimer = null;
  }
  const payload = pendingSavePayload;
  pendingSavePayload = null;
  if (payload) performSave(payload.userId, payload.store);
}

/** 订阅"另一个窗口改了这个账号的聊天树"。
 *
 *  多开窗口时每个页面各持一份内存快照，磁盘只在写盘时按会话粒度合并 ——
 *  所以 A 窗口新建/改名/解绑的会话，B 窗口在刷新之前一直看不到，反过来 B 窗口
 *  随后的一次写盘还会把自己的旧快照贴回磁盘。用户看到的就是"另开一个窗口就冒出
 *  一堆记录 / 对话挂在已删除的项目下，刷新后才正常"。这里监听 storage 事件把
 *  外部改动即时合回内存，两个窗口不再各说各话。
 *
 *  只读不写：回调里不得再触发写盘，否则两个窗口会互相唤醒形成写盘乒乓。 */
export function subscribeChatStoreChanges(
  userId: string | null | undefined,
  handler: (disk: ChatStore) => void,
): () => void {
  const key = userScopedKey(STORAGE_KEY, userId);
  if (!key || typeof window === 'undefined') return () => { /* noop */ };
  const onStorage = (e: StorageEvent) => {
    if (e.key !== key) return;
    handler(loadChatStore(userId));
  };
  window.addEventListener('storage', onStorage);
  return () => window.removeEventListener('storage', onStorage);
}

if (typeof window !== 'undefined') {
  // Another tab wrote the chat tree: the next save must merge with the real disk copy.
  window.addEventListener('storage', (e) => {
    if (!e.key || e.key.startsWith(`${STORAGE_KEY}:`)) lastPersisted = null;
  });
  // pagehide fires reliably on tab close / navigation in all browsers.
  window.addEventListener('pagehide', () => flushChatStore());
  // visibilitychange→hidden covers tab background / mobile app switch where
  // the OS may kill the page before pagehide arrives.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushChatStore();
  });
}

/**
 * 读写一个「JSON 对象」型 localStorage 偏好项。
 *
 * 这个 guard + try/JSON.parse + 类型兜底的组合此前在 catalogStore / uiStore /
 * automationChatStore 里各抄了一遍；新的偏好项直接用这两个函数，别再抄第五份。
 * 需要按账号隔离的数据请先用 {@link userScopedKey} 包一下 key。
 */
/**
 * 写一个 localStorage 项，永不抛。
 *
 * 浏览器的 localStorage 配额是**按站点**算的（约 5MB）。一旦被撑满，哪怕只写
 * 几十字节也会抛 QuotaExceededError；而这类写入散落在主题、语言、界面偏好、
 * 模型选择等各处，其中发生在 React 渲染 / 副作用里的那一次会被顶层错误边界接住，
 * 整页退化成"页面显示遇到异常"——一个无关紧要的偏好写不进去，不该有这种后果。
 * 新增的 localStorage 写入一律走这两个函数，别再写裸 setItem / removeItem。
 *
 * @returns 是否真的写进去了（调用方通常不关心）
 */
export function writeLocal(key: string, value: string): boolean {
  if (typeof window === 'undefined') return false;
  try {
    window.localStorage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

/** 读取一个 localStorage 项，永不抛（存储不可用时返回 null）。 */
export function readLocal(key: string): string | null {
  if (typeof window === 'undefined') return null;
  try { return window.localStorage.getItem(key); } catch { return null; }
}

/** 删除一个 localStorage 项，永不抛。 */
export function removeLocal(key: string): void {
  if (typeof window === 'undefined') return;
  try { window.localStorage.removeItem(key); } catch { /* ignore */ }
}

export function loadJsonPref<T extends object>(key: string, fallback: T): T {
  if (typeof window === 'undefined') return fallback;
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === 'object' ? (parsed as T) : fallback;
  } catch {
    return fallback;
  }
}

export function saveJsonPref(key: string, value: object) {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch { /* localStorage unavailable (private mode / quota) */ }
}

export function nowId(prefix = 'chat') {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  const ts = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  // Random suffix: without it, two "new chats" created within the same second
  // collide on an identical id, and the backend merges their messages into one
  // conversation — causing cross-session content bleed.
  const rand = Math.random().toString(36).slice(2, 8);
  return `${prefix}_${ts}_${rand}`;
}

/** 只在浏览器里存在、还没在服务端建档的对话 id（点了「新对话」但一句话没发）。
 *
 *  这类 id 刷新后仍会被恢复成「当前对话」，前端随后拿它去问会话详情 / 待确认 /
 *  待回答提问，服务端一律 404。功能上这就是「没东西可恢复」，但浏览器会把每个
 *  404 响应打成红色报错，看着像页面坏了。登记下来，就能在发请求前先跳过。
 *
 *  登记只增不减：这段对话一旦真发了消息，它就有了本地消息、也会进
 *  backendSessionIds，isLocalDraftChat 的另外两个条件不再成立，登记项自然失效。
 *  按账号隔离并封顶，避免长期积累。 */
const DRAFT_CHAT_IDS_KEY = 'hugagent_ui_draft_chat_ids_v1';
const DRAFT_CHAT_IDS_MAX = 50;

function readDraftChatIds(userId: string | null | undefined): string[] {
  const key = userScopedKey(DRAFT_CHAT_IDS_KEY, userId);
  if (!key || typeof window === 'undefined') return [];
  try {
    const parsed = JSON.parse(window.localStorage.getItem(key) || '[]');
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

export function registerDraftChatId(userId: string | null | undefined, chatId: string) {
  const key = userScopedKey(DRAFT_CHAT_IDS_KEY, userId);
  if (!key || !chatId || typeof window === 'undefined') return;
  const next = [...readDraftChatIds(userId).filter((id) => id !== chatId), chatId]
    .slice(-DRAFT_CHAT_IDS_MAX);
  try { window.localStorage.setItem(key, JSON.stringify(next)); } catch { /* ignore */ }
}

export function isDraftChatId(userId: string | null | undefined, chatId: string): boolean {
  return !!chatId && readDraftChatIds(userId).includes(chatId);
}

// Runtime evidence of a newly allocated ID. The persisted draft registry also
// contains old sent chats, so it cannot authorize changing their execution location.
const newDraftIds = new Set<string>();
export function isNewDraftChatId(chatId: string): boolean {
  return newDraftIds.has(chatId);
}

/** 新开一段本地对话：生成 id 的同时登记为草稿。 */
export function newDraftChatId(userId: string | null | undefined): string {
  const id = nowId('chat');
  registerDraftChatId(userId, id);
  newDraftIds.add(id);
  return id;
}

/**
 * 把一条 tool_result 事件归到它自己那张工具卡上。身份只有 tool_call_id：带了 id 却没找到卡片时
 * 绝不能退回按工具名找（并发跑 8 个 read_image 时会认错），返回 -1 让调用方另记一条。
 * 只有事件完全没带 id 时才按名字兜底。后端 `core/chat/messages/tool_log.py::attach_tool_result` 同一套规矩。
 */

export function normalizeToolId(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const id = value.trim();
  return id.length > 0 ? id : undefined;
}

interface ToolCardLike {
  id?: unknown;
  name?: string;
  status?: string;
}

/**
 * 按 id 找卡片；同一个 id 有多张时认还没收口的那张：按响应重新编号的网关会让 `call_0` 既指上一轮
 * 已跑完的调用，也指这一轮的。后端 `core/chat/messages/tool_log.py::upsert_tool_call` 同一套规矩。
 */
export function toolCardIndexById(cards: ToolCardLike[], toolId: string): number {
  let settled = -1;
  for (let i = 0; i < cards.length; i++) {
    if (normalizeToolId(cards[i].id) !== toolId) continue;
    if (cards[i].status === 'running' || cards[i].status === 'pending') return i;
    if (settled < 0) settled = i;
  }
  return settled;
}

function lastRunningToolIndex(cards: ToolCardLike[], name?: string): number {
  for (let i = cards.length - 1; i >= 0; i--) {
    if (cards[i].status !== 'running') continue;
    if (name && cards[i].name !== name) continue;
    return i;
  }
  return -1;
}

export function resolveToolCardIndex(
  cards: ToolCardLike[],
  eventToolId: string | undefined,
  eventToolName: string | undefined,
  options: { fallbackToAnyRunning?: boolean } = {},
): number {
  if (eventToolId) {
    // 带 id 就以 id 为准；找不到就是找不到，不再往下猜。
    return toolCardIndexById(cards, eventToolId);
  }
  if (eventToolName) {
    const byName = lastRunningToolIndex(cards, eventToolName);
    if (byName >= 0) return byName;
  }
  return options.fallbackToAnyRunning ? lastRunningToolIndex(cards) : -1;
}

/**
 * 把一条 subagent_event 归到它所属的父工具卡上。报了 parent_tool_id 就只认这个 id（并行子智能体
 * 按名字认领会串卡），认不到返回 -1，调用方丢弃。名字兜底只留给没带 id 的事件：批量作业的
 * job_progress 拿不到 CURRENT_TOOL_CALL_ID 时就是这种形状。
 */
export function resolveSubagentParentIndex(
  cards: ToolCardLike[],
  parentToolId: string | undefined,
  parentToolName: string,
): number {
  if (parentToolId) {
    // 子步骤是父调用还在跑的时候冒出来的 → 同 id 认未收口的那张（同 toolCardIndexById）。
    return toolCardIndexById(cards, parentToolId);
  }
  for (let i = cards.length - 1; i >= 0; i--) {
    if (cards[i]?.name === parentToolName) return i;
  }
  return -1;
}

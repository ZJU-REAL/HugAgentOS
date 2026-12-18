/**
 * 个人助手（components/personal-agent）的共享常量。
 * 上限与后端 personal_agent/identity/config.py 一致，改值先改后端。
 */

// ── 取值词表 ──

/** Canvas renderer id for the Personal Agent cloud computer view. 消费方：personal-agent/computer/ComputerCanvas、personal-agent/computer/PersonalComputers。 */
export const COMPUTER_CANVAS = 'personal-agent-computer';

/** Default name, after HugAgentOS. Users rename it in settings or by asking the agent. 消费方：personal-agent/PersonalAgentPanel、personal-agent/settings/AgentIdentity、personal-agent/shared/agentName、personalAgentEdition。 */
export const DEFAULT_AGENT_NAME = 'Hugo';

/** Page types in the order the index groups them; labels match personal_agent/memory/layout.py. 消费方：personal-agent/workspace/MemoryWiki、personal-agent/workspace/memoryLabels。 */
export const PAGE_TYPES: { key: string; label: string }[] = [
  { key: 'person', label: '人' },
  { key: 'org', label: '组织' },
  { key: 'project', label: '项目' },
  { key: 'topic', label: '决定' },
  { key: 'procedure', label: '做法' },
];

/** Who wrote a change. The agent's own writing carries its name. 消费方：personal-agent/workspace/memoryLabels。 */
export const WRITERS: Record<string, string> = { analyzer: '每晚整理：分析', organizer: '每晚整理：整理', user: '你', system: '系统' };

/** 记忆变更筛选里可选的写入方。 消费方：personal-agent/workspace/MemoryChanges。 */
export const WRITER_KEYS = ['online', ...Object.keys(WRITERS)];

// ── 限制与超时 ──

// Mirrors the backend limits in personal_agent/identity/config.py.
// 个人助手同时运行任务数的默认值；对应后端 personal_agent/identity/config.py。 消费方：personal-agent/settings/PersonalSettings。
export const DEFAULT_CONCURRENCY = 3;

/** 个人助手同时运行任务数的上限；对应后端 personal_agent/identity/config.py。 消费方：personal-agent/settings/PersonalSettings。 */
export const MAX_CONCURRENCY = 8;

/** 个人助手名字的最大长度；对应后端 personal_agent/identity/config.py。 消费方：personal-agent/settings/AgentIdentity。 */
export const MAX_NAME_LENGTH = 30;

// Messages per page: the newest page opens the chat and is what each change refreshes; scrolling up loads the next.
// 消费方：personal-agent/conversation/useConversationFeed。
export const MESSAGE_PAGE = 30;

import type { UserAgentItem } from '../../stores/agentStore';
import { CapabilityIcon } from '../catalog/CapabilityIcon';

// 内置智能体按名称有自己的图标；历史名称（改称「智能体」前入库的）也要能查到
const NAMED: Record<string, string> = {
  报告生成智能体: '/home/agent-icons/report.svg', 知识检索智能体: '/home/agent-icons/knowledge.svg',
  报告生成子智能体: '/home/agent-icons/report.svg', 知识检索子智能体: '/home/agent-icons/knowledge.svg',
  报告撰写: '/home/agent-icons/report-writing.svg', 知识检索: '/home/agent-icons/knowledge-search.svg', 智能问答: '/home/agent-icons/qa.svg',
  数据分析: '/home/agent-icons/data-analysis.svg', 政策解读: '/home/agent-icons/policy.svg', 信息提取: '/home/agent-icons/info-extract.svg',
  材料分析: '/home/agent-icons/material-analysis.svg', 流程指引: '/home/agent-icons/process-guide.svg',
};

/** 没有头像时，按 id 稳定地从图标库里挑一个，和改版前一致。 */
export function getRandomIconUrl(key: string): string {
  let hash = 0;
  for (let i = 0; i < key.length; i++) hash = ((hash << 5) - hash + key.charCodeAt(i)) | 0;
  return `/home/random-icons/${encodeURIComponent(`Frame ${442 + (Math.abs(hash) % 31)}.svg`)}`;
}

/** 智能体图标：配置的头像（图片或表情），没有就用它名字对应的或图标库里的彩色图标。 */
export function AgentIcon({ agent, size }: { agent: Pick<UserAgentItem, 'agent_id' | 'name' | 'avatar'>; size: number; colorIndex?: number }) {
  const avatar = agent.avatar?.trim() || NAMED[agent.name] || getRandomIconUrl(agent.agent_id || agent.name);
  return <CapabilityIcon icon={avatar} name={agent.name} size={size} />;
}

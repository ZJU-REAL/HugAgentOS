import { useState } from 'react';
import { Segmented } from 'antd';
import { createAgentApiKey, listAgentApiKeys, revealAgentApiKey, revokeAgentApiKey, toggleAgentApiKey } from '../../api/agentApi';
import { t } from '../../i18n';
import type { UserAgentItem } from '../../stores/agentStore';
import { LibraryDetail } from '../catalog/library';
import { ApiKeyManager } from '../common/ApiKeyManager';
import { StandaloneLinkCard } from '../common/StandaloneLinkCard';
import { AgentApiCalls } from './AgentApiCalls';
import { AgentApiGuide } from './AgentApiGuide';

const agentKeys = { list: listAgentApiKeys, create: createAgentApiKey, toggle: toggleAgentApiKey, revoke: revokeAgentApiKey, reveal: revealAgentApiKey };

/** 智能体的 API：密钥、调用方式、调用记录和对话链接。 */
export function AgentApi({ agent, onBack }: { agent: UserAgentItem; onBack: () => void }) {
  const [tab, setTab] = useState<'keys' | 'guide' | 'calls'>('keys');
  return <LibraryDetail wide title={`${agent.name} API`} onBack={onBack}>
    <div><Segmented value={tab} onChange={setTab} options={[{ value: 'keys', label: t('密钥') }, { value: 'guide', label: t('调用方式') }, { value: 'calls', label: t('调用记录') }]} /></div>
    {tab === 'keys' && <><ApiKeyManager key={agent.agent_id} resourceId={agent.agent_id} api={agentKeys} /><StandaloneLinkCard kind="agents" resourceId={agent.agent_id} /></>}
    {tab === 'guide' && <AgentApiGuide agent={agent} />}
    {tab === 'calls' && <AgentApiCalls agentId={agent.agent_id} />}
  </LibraryDetail>;
}

import { useState } from 'react';
import { Button, Segmented } from 'antd';
import { createAgentApiKey, listAgentApiKeys, revealAgentApiKey, revokeAgentApiKey, toggleAgentApiKey } from '../../api/agentApi';
import { t } from '../../i18n';
import type { UserAgentItem } from '../../stores/agentStore';
import { LibraryDetail } from '../catalog/library';
import { ApiKeyManager } from '../common/ApiKeyManager';
import { StandaloneLinkCard } from '../common/StandaloneLinkCard';
import { AskCard } from '../ui';
import { AgentApiCalls } from './AgentApiCalls';
import { AgentApiGuide } from './AgentApiGuide';

const agentKeys = { list: listAgentApiKeys, create: createAgentApiKey, toggle: toggleAgentApiKey, revoke: revokeAgentApiKey, reveal: revealAgentApiKey };

/** 智能体的 API：密钥、调用方式、调用记录和免登录链接。 */
export function AgentApi({ agent, onBack, onEnable }: { agent: UserAgentItem; onBack: () => void; onEnable: () => void }) {
  const [tab, setTab] = useState<'keys' | 'guide' | 'calls'>('keys');
  return <LibraryDetail wide title={`${agent.name} API`} onBack={onBack}>
    {!agent.is_enabled && <AskCard title={t('智能体停用了，API 还能调用')} actions={<Button size="small" onClick={onEnable}>{t('启用')}</Button>} />}
    <div><Segmented value={tab} onChange={setTab} options={[{ value: 'keys', label: t('密钥') }, { value: 'guide', label: t('调用方式') }, { value: 'calls', label: t('调用记录') }]} /></div>
    {tab === 'keys' && <><ApiKeyManager key={agent.agent_id} resourceId={agent.agent_id} api={agentKeys} /><StandaloneLinkCard kind="agents" resourceId={agent.agent_id} /></>}
    {tab === 'guide' && <AgentApiGuide agent={agent} />}
    {tab === 'calls' && <AgentApiCalls agentId={agent.agent_id} />}
  </LibraryDetail>;
}

import { useState } from 'react';
import { Segmented, Select } from 'antd';
import { createAgentApiKey, listAgentApiKeys, revealAgentApiKey, revokeAgentApiKey, toggleAgentApiKey } from '../../api/agentApi';
import { t } from '../../i18n';
import type { UserAgentItem } from '../../stores/agentStore';
import { LibraryDetail, LibrarySection } from '../catalog/library';
import { ApiKeyManager } from '../common/ApiKeyManager';
import { StandaloneLinkCard } from '../common/StandaloneLinkCard';
import { AgentApiCalls } from './AgentApiCalls';
import { capabilitiesRouteLocal, getApiUrl } from '../../api';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { agentApiExamples, resolveAgentApiEndpoint } from '../../utils/agentApiExamples';
import { CopyButton } from '../common/CopyButton';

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

const RETURNS = {
  stream: 'data: {"type":"text","content":"…"}\ndata: {"type":"text","content":"…"}\ndata: [DONE]',
  json: '{\n  "response": "…",\n  "chat_id": "…",\n  "sources": [],\n  "artifacts": []\n}',
};

function AgentApiGuide({ agent }: { agent: UserAgentItem }) {
  const [language, setLanguage] = useState<'curl' | 'python'>('curl');
  const [mode, setMode] = useState<'stream' | 'json'>('stream');
  const deployment = useDeploymentModeStore();
  const local = deployment.activeLocal || (deployment.provisionMode === 'dual' && capabilitiesRouteLocal());
  const endpoint = resolveAgentApiEndpoint({
    origin: window.location.origin, apiBase: getApiUrl(), isDesktop: deployment.isDesktop, local, serverBase: deployment.serverBase,
    localBase: deployment.localBase || (deployment.activeLocal ? deployment.serverBase : ''),
  });
  if (!endpoint) return <div role="alert">{t('服务未连接，无法获取接口地址')}</div>;
  const example = agentApiExamples(endpoint, mode === 'stream', agent.agent_id)[language];
  return <>
    <div className="jx-libLine">
      <Select size="small" aria-label={t('语言')} value={language} onChange={setLanguage} options={[{ value: 'curl', label: 'cURL' }, { value: 'python', label: 'Python' }]} />
      <Select size="small" aria-label={t('响应方式')} value={mode} onChange={setMode} options={[{ value: 'stream', label: t('流式') }, { value: 'json', label: t('一次返回') }]} />
      <CopyButton size="small" text={example}>{t('复制')}</CopyButton>
    </div>
    <pre className="jx-libCode">{example}</pre>
    <LibrarySection title={t('返回')}><pre className="jx-libCode">{RETURNS[mode]}</pre></LibrarySection>
    <div className="jx-libMuted">{t('密钥只能调用“{name}”，不能用你的记忆、我的空间和工作账号', { name: agent.name })}{local && t('。这个地址只能在本机访问')}</div>
  </>;
}

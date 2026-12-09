import { useState } from 'react';
import { Select } from 'antd';
import { capabilitiesRouteLocal, getApiUrl } from '../../api';
import { t } from '../../i18n';
import type { UserAgentItem } from '../../stores/agentStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { agentApiExamples, resolveAgentApiEndpoint } from '../../utils/agentApiExamples';
import { LibrarySection } from '../catalog/library';
import { CopyButton } from '../common/CopyButton';

const RETURNS = {
  stream: 'data: {"type":"text","content":"…"}\ndata: {"type":"text","content":"…"}\ndata: [DONE]',
  json: '{\n  "response": "…",\n  "chat_id": "…",\n  "sources": [],\n  "artifacts": []\n}',
};

export function AgentApiGuide({ agent }: { agent: UserAgentItem }) {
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

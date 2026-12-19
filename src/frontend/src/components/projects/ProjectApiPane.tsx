import { useState } from 'react';
import { Input, Segmented } from 'antd';
import { RotateCw } from 'lucide-react';
import { getApiUrl, isLocalProject, apiRequest, projectTargetHeaders, unwrapData, type ApiKeyItem } from '../../api';
import { useAuthStore } from '../../stores/authStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import type { ProjectDetail } from '../../types';
import { resolveAgentApiEndpoint } from '../../utils/agentApiExamples';
import { projectApiExample } from '../../utils/projectApiExamples';
import { ApiKeyManager } from '../common/ApiKeyManager';
import { CopyButton } from '../common/CopyButton';
import { StandaloneLinkCard } from '../common/StandaloneLinkCard';
import { Blank, IconButton } from '../ui';
import { t } from '../../i18n';
import '../../styles/api-access.css';

const projectKeys = { list: listProjectApiKeys, create: createProjectApiKey, toggle: toggleProjectApiKey, revoke: revokeProjectApiKey, reveal: revealProjectApiKey };
const newChatId = () => `project-api-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

function CallExample({ projectId }: { projectId: string }) {
  const [stream, setStream] = useState(false);
  const [chatId, setChatId] = useState(newChatId);
  const deployment = useDeploymentModeStore();
  const endpoint = resolveAgentApiEndpoint({
    origin: window.location.origin, apiBase: getApiUrl(), isDesktop: deployment.isDesktop,
    local: deployment.activeLocal || (deployment.provisionMode === 'dual' && isLocalProject(projectId)), serverBase: deployment.serverBase,
    localBase: deployment.localBase || (deployment.activeLocal ? deployment.serverBase : ''),
  });
  if (!endpoint) return <Blank error title={t('未连接到服务，暂无接口地址')} onRetry={() => window.location.reload()} />;
  const valid = /^[A-Za-z0-9_-]{1,64}$/.test(chatId);
  const example = projectApiExample(endpoint, projectId, stream, chatId);
  return <section className="jx-apiAccess">
    <header><h3>{t('调用示例')}</h3><CopyButton size="small" text={example} disabled={!valid}>{t('复制')}</CopyButton></header>
    <div className="jx-apiAccess-form"><span>chat_id</span>
      <Input aria-label="chat_id" value={chatId} maxLength={64} status={valid ? undefined : 'error'} onChange={event => setChatId(event.target.value)} />
      <IconButton label={t('新会话')} icon={<RotateCw />} onClick={() => setChatId(newChatId())} />
      <Segmented size="small" aria-label={t('响应方式')} value={stream ? 'SSE' : 'JSON'} onChange={value => setStream(value === 'SSE')} options={['JSON', 'SSE']} />
    </div>
    {valid ? <pre>{example}</pre> : <div className="is-error" role="alert">{t('chat_id 仅支持字母、数字、下划线和短横线')}</div>}
  </section>;
}

export default function ProjectApiPane({ project }: { project: ProjectDetail }) {
  const canUseApiKey = useAuthStore(s => s.authUser?.can_use_api_key === true);
  const canManage = canUseApiKey && (project.permission === 'admin' || project.permission === 'edit');
  return <div className="jx-projectApi">
    {canManage && <StandaloneLinkCard kind="projects" resourceId={project.project_id} />}
    {canManage && <ApiKeyManager resourceId={project.project_id} api={projectKeys} />}
    <CallExample projectId={project.project_id} />
    <div className="jx-projectApi-id">{t('项目 ID')} <span>{project.project_id}</span>
      <CopyButton type="text" size="small" text={project.project_id} aria-label={t('复制项目 ID')} /></div>
  </div>;
}

interface ProjectApiKey extends ApiKeyItem { project_id: string }
const base = (projectId: string) => `/v1/projects/${encodeURIComponent(projectId)}/api-keys`;
const options = (projectId: string, signal?: AbortSignal) => ({
  headers: projectTargetHeaders(projectId), signal,
});

async function listProjectApiKeys(projectId: string, signal?: AbortSignal): Promise<ProjectApiKey[]> {
  const data = unwrapData<{ items: ProjectApiKey[] }>(await apiRequest(base(projectId), options(projectId, signal)));
  return data.items;
}
async function createProjectApiKey(projectId: string, name: string, expiresInDays: number | null, signal?: AbortSignal): Promise<ProjectApiKey> {
  return unwrapData(await apiRequest(base(projectId), {
    ...options(projectId, signal), method: 'POST', body: JSON.stringify({ name, expires_in_days: expiresInDays }),
  }));
}
async function toggleProjectApiKey(projectId: string, keyId: string, enabled: boolean, signal?: AbortSignal): Promise<ProjectApiKey> {
  return unwrapData(await apiRequest(`${base(projectId)}/${encodeURIComponent(keyId)}`, {
    ...options(projectId, signal), method: 'PATCH', body: JSON.stringify({ enabled }),
  }));
}
async function revokeProjectApiKey(projectId: string, keyId: string, signal?: AbortSignal): Promise<void> {
  await apiRequest(`${base(projectId)}/${encodeURIComponent(keyId)}`, { ...options(projectId, signal), method: 'DELETE' });
}
async function revealProjectApiKey(projectId: string, keyId: string, signal?: AbortSignal): Promise<string> {
  const key = unwrapData<ProjectApiKey>(await apiRequest(
    `${base(projectId)}/${encodeURIComponent(keyId)}/reveal`, options(projectId, signal),
  ));
  return key.api_key || '';
}

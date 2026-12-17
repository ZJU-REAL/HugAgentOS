import type { ReactNode } from 'react';
import { Button, type MenuProps } from 'antd';
import { useEditionAgentPolicy } from '../../agentEdition';
import { t } from '../../i18n';
import type { AvailableResources, UserAgentItem } from '../../stores/agentStore';
import { formatDayLabel } from '../../utils/listTime';
import { CapabilityComposer } from '../catalog/CapabilityComposer';
import { LibraryDetail, LibraryFacts, LibraryProse } from '../catalog/library';
import { AgentIcon } from './AgentIcon';
import { DEFAULT_AGENT_MAX_ITERS } from '../../constants/catalog';

interface AgentDetailProps { agent: UserAgentItem; resources: AvailableResources | null; source?: string; menu: MenuProps['items']; onEdit?: () => void; children?: ReactNode }

export function AgentDetail({ agent, resources, source, menu, onEdit, children }: AgentDetailProps) {
  const policy = useEditionAgentPolicy();
  const builtin = agent.owner_type === 'builtin';
  const names = (ids: string[], options?: Array<{ id: string; name: string }>) => (ids || []).map(id => options?.find(item => item.id === id)?.name ?? id);
  const abilities = [...names(agent.skill_ids, resources?.skills), ...names(agent.mcp_server_ids, resources?.mcp_servers), ...names(agent.plugin_ids, resources?.plugins)];
  const dates = [agent.updated_at && t('{date} 更新', { date: formatDayLabel(agent.updated_at) }), agent.created_at && t('{date} 创建', { date: formatDayLabel(agent.created_at) })];
  return <LibraryDetail icon={<AgentIcon agent={agent} size={24} />} title={agent.name} menu={menu} actions={onEdit && <Button size="small" onClick={onEdit}>{t('编辑')}</Button>}
    footer={agent.is_enabled && <CapabilityComposer key={agent.agent_id} placeholder={t('问“{name}”', { name: agent.name })} use={{ agent }} />}>
    {children}
    <LibraryProse markdown={agent.system_prompt || agent.description} />
    <LibraryFacts items={[
      { label: t('开场白'), value: agent.welcome_message },
      { label: t('可用能力'), value: builtin ? t('你启用的全部技能、连接器和插件') : abilities.join(t('、')) },
      { label: t('知识库'), value: builtin ? t('你能查看的全部') : undefined },
      { label: t('权限'), value: builtin ? t('和你的账号相同') : undefined },
      { label: t('谁能用'), value: builtin ? undefined : agent.owner_type === 'user' ? t('仅自己') : policy.scopeLabel(agent) },
      { label: t('简介'), value: agent.system_prompt ? agent.description : undefined },
      { label: t('推理轮次'), value: t('最多 {n} 轮', { n: agent.max_iters ?? DEFAULT_AGENT_MAX_ITERS }) },
      { label: t('完整对话'), value: agent.extra_config?.shared_context ? t('被调用时读取') : t('被调用时不读取') },
      { label: t('来源'), value: builtin ? t('系统自带') : source },
      { label: t('版本'), value: builtin ? undefined : [agent.version || 'V1.0', ...dates].filter(Boolean).join(t('，')) },
    ]} />
  </LibraryDetail>;
}

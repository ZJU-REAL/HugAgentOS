import { Button } from 'antd';
import { t } from '../../i18n';
import type { AgentMarketplaceFetchers, MarketplaceAgent } from '../../types';
import { DetailError, LibraryDetail, LibraryFacts, LibraryProse, LibrarySection, useMarketDetail } from '../catalog/library';
import { AskCard } from '../ui';
import { AgentIcon } from './AgentIcon';

export function MarketAgentIcon({ agent, size }: { agent: MarketplaceAgent; size: number }) {
  return <AgentIcon agent={{ agent_id: agent.slug, name: agent.name, avatar: agent.avatar }} size={size} />;
}

interface DetailProps {
  agent: MarketplaceAgent; load: AgentMarketplaceFetchers['loadDetail']; scopeLabel?: string; installText?: string; relist?: React.ReactNode; busy: boolean; missing?: { secrets: number; dropped: number }; open?: () => void;
  menu: React.ComponentProps<typeof LibraryDetail>['menu']; controls: (reload: () => Promise<void>) => React.ReactNode; onInstall: () => void;
}

export function AgentMarketDetail({ agent, load, scopeLabel, installText = t('安装'), relist, busy, missing, open, menu, controls, onInstall }: DetailProps) {
  const { data, error, reload } = useMarketDetail(agent.slug, load);
  const abilities = [
    agent.skill_count > 0 && t('{n} 个技能', { n: agent.skill_count }), agent.mcp_count > 0 && t('{n} 个连接器', { n: agent.mcp_count }), agent.plugin_count > 0 && t('{n} 个插件', { n: agent.plugin_count }),
  ].filter(Boolean).join(t('、'));
  return <LibraryDetail icon={<MarketAgentIcon agent={agent} size={24} />} title={agent.name} menu={menu} actions={<>
    {relist || (agent.installed ? open && <Button size="small" onClick={open}>{t('打开')}</Button> : <Button type="primary" size="small" loading={busy} onClick={onInstall}>{installText}</Button>)}
  </>}>
    {!!missing?.secrets && <AskCard title={t('有 {n} 项能力要填密钥才能用', { n: missing.secrets })} actions={open && <Button type="primary" size="small" onClick={open}>{t('前往填写')}</Button>} />}
    {!!missing?.dropped && <div>{t('有 {n} 项能力这里没有，已经跳过', { n: missing.dropped })}</div>}
    <DetailError reason={error} onRetry={() => void reload()} />
    {agent.summary && <div>{agent.summary}</div>}
    {controls(reload)}
    {!!data?.suggested_questions?.length && <LibrarySection title={t('可以这样问')}>{data.suggested_questions.map(question => <div key={question}>{question}</div>)}</LibrarySection>}
    {data?.system_prompt && <LibrarySection title={t('做什么')}><LibraryProse markdown={data.system_prompt} /></LibrarySection>}
    <LibraryFacts items={[
      { label: t('可用能力'), value: abilities }, { label: t('分类'), value: agent.category }, { label: t('标签'), value: agent.tags?.join(t('、')) },
      { label: t('作者'), value: agent.author }, { label: t('安装后'), value: agent.installed ? undefined : scopeLabel },
      { label: t('版本'), value: agent.version && `v${agent.version.replace(/^v/i, '')}` },
    ]} />
  </LibraryDetail>;
}

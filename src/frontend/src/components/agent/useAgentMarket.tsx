import { useCallback, useState } from 'react';
import { message } from 'antd';
import { t } from '../../i18n';
import type { AgentMarketplaceFetchers, MarketplaceAgent } from '../../types';
import { getOntologyBuildFailure, type OntologyBuildFailure } from '../../utils/apiError';
import { OntologyBuildValidationModal } from '../common/OntologyBuildValidationModal';
import { useMarketItems, type MarketSource } from '../catalog/library';
import { useMarketAdmin } from '../catalog/library/useMarketAdmin';
import { AgentMarketDetail, MarketAgentIcon } from './AgentMarketDetail';

export interface AgentMarketOptions {
  active: boolean;
  fetchers: AgentMarketplaceFetchers;
  onInstalled?: () => void;
  scopeLabel?: string;
  /** 安装按钮的文字，例如后台的「安装给全员」 */
  installText?: string;
  open?: (agent: MarketplaceAgent) => (() => void) | undefined;
}

/** 智能体市场的数据和详情。 */
export function useAgentMarket({ active, fetchers, onInstalled, scopeLabel, installText, open }: AgentMarketOptions): MarketSource {
  // 装好的排后面；只在加载时排一次
  const load = useCallback(async () => [...((await fetchers.loadList()).items || [])].sort((a, b) => Number(!!a.installed) - Number(!!b.installed)), [fetchers]);
  const { items, setItems, loading, error, reload } = useMarketItems(active, load, t('智能体市场没有加载出来'));
  const [busy, setBusy] = useState('');
  const [missing, setMissing] = useState<Record<string, { secrets: number; dropped: number }>>({});
  const [buildFailure, setBuildFailure] = useState<OntologyBuildFailure | null>(null);
  const admin = useMarketAdmin({ kind: 'agent', fetchers, items, setItems, nameOf: agent => agent.name, iconOf: agent => <MarketAgentIcon agent={agent} size={18} />, reload });

  const install = async (agent: MarketplaceAgent) => {
    setBusy(agent.slug);
    try {
      const { install_report: report } = await fetchers.install(agent.slug);
      setMissing(current => ({ ...current, [agent.slug]: { secrets: report?.needs_secret?.length || 0, dropped: report?.dropped?.length || 0 } }));
      message.success(t('“{name}”已安装', { name: agent.name }));
      setItems(current => current.map(item => (item.slug === agent.slug ? { ...item, installed: true } : item)));
      onInstalled?.();
    } catch (reason) {
      const failure = getOntologyBuildFailure(reason);
      if (failure) setBuildFailure(failure);
      else message.error(reason instanceof Error ? reason.message : t('安装失败'));
    } finally { setBusy(''); }
  };

  return {
    loading, error, reload, batch: admin.batch,
    dialogs: <OntologyBuildValidationModal failure={buildFailure} onClose={() => setBuildFailure(null)} />,
    entries: items.map(agent => ({
      id: agent.slug, name: agent.name, category: agent.category, keywords: `${agent.summary} ${(agent.tags || []).join(' ')} ${agent.author}`,
      icon: <MarketAgentIcon agent={agent} size={18} />, note: admin.note(agent), menu: admin.menu(agent),
      installed: agent.installed, installing: busy === agent.slug, install: () => void install(agent),
    })),
    detail: slug => {
      const agent = items.find(item => item.slug === slug);
      return agent ? <AgentMarketDetail key={slug} agent={agent} load={fetchers.loadDetail} scopeLabel={scopeLabel} busy={busy === slug} missing={missing[slug]}
        open={agent.installed ? open?.(agent) : undefined} menu={admin.menu(agent)} installText={installText} relist={admin.relist(agent)} controls={reloadDetail => admin.controls(agent, reloadDetail)} onInstall={() => void install(agent)} /> : null;
    },
  };
}

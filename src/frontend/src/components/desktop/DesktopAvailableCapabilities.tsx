import { useCallback, useEffect, useState } from 'react';
import { Button, message } from 'antd';
import { t } from '../../i18n';
import { useAbilityTab } from '../../routing/subPages';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import type { AbilityTabKey } from '../../types';
import { stripMarkdown } from '../../utils/markdown';
import { CapabilityIcon } from '../catalog/CapabilityIcon';
import { CapabilityLibrary, LibraryDetail, useLibrarySelection } from '../catalog/library';
import { AskCard } from '../ui';
import { desktopCapabilityRequest } from './capabilitySyncApi';
import { ABILITY_TAB_TITLE } from '../../constants/catalog';

interface Item { install_id: string; key?: string; name?: string; runtime_name?: string; display_name?: string; description?: string; enabled?: boolean; usable?: boolean; readiness?: { ready: boolean }; resolution?: { outcome: string } }

const KINDS: Record<AbilityTabKey, string> = { agents: 'agent', skills: 'skill', mcp: 'mcp', plugins: 'plugin' };
const nameOf = (item: Item) => item.display_name || item.name || item.runtime_name || item.key || item.install_id;

/** 能力没有同步完时，只列出已经能用的。 */
export function DesktopAvailableCapabilities() {
  const tab = useAbilityTab();
  const [items, setItems] = useState<Item[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [query, setQuery] = useState('');
  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await desktopCapabilityRequest<{ items: Item[] }>(`installations?kind=${KINDS[tab]}`);
      return data.items.filter(item => item.enabled !== false && item.usable !== false && item.readiness?.ready && item.resolution?.outcome === 'chosen');
    } catch { setError(t('没有读到可用能力')); return []; }
    finally { setLoading(false); }
  }, [tab]);
  useEffect(() => {
    let active = true;
    setItems([]);
    void load().then(next => { if (active) setItems(next); });
    return () => { active = false; };
  }, [load]);

  const retry = async () => {
    setRetrying(true);
    try { await desktopCapabilityRequest('sync/retry', 'POST'); useDeploymentModeStore.setState({ capabilityGateOpen: true }); }
    catch (problem) { message.error(problem instanceof Error ? problem.message : t('重试未完成')); }
    finally { setRetrying(false); }
  };
  const needle = query.trim().toLowerCase();
  const groups = [{ key: 'ready', rows: items.filter(item => nameOf(item).toLowerCase().includes(needle)).map(item => ({ id: item.install_id, name: nameOf(item), icon: <CapabilityIcon name={nameOf(item)} /> })) }];
  const selection = useLibrarySelection(groups);
  const selected = items.find(item => item.install_id === selection.id);
  const kind = t(ABILITY_TAB_TITLE[tab]);
  return <div className="jx-abilityCenter">
    <CapabilityLibrary title={kind} groups={groups} selection={selection} loading={loading} error={error} onRetry={() => void load().then(setItems)} search={{ value: query, onChange: setQuery }}
      notice={!loading && !error && <AskCard title={items.length ? t('有些{kind}没有同步，先用这些', { kind }) : t('还没有同步任何{kind}', { kind })} actions={
        <Button type={items.length ? 'default' : 'primary'} size="small" loading={retrying} onClick={() => void retry()}>{items.length ? t('重新同步') : t('同步')}</Button>} />}>
      {selected && <LibraryDetail icon={<CapabilityIcon name={nameOf(selected)} size={24} />} title={nameOf(selected)}><div>{stripMarkdown(selected.description)}</div></LibraryDetail>}
    </CapabilityLibrary>
  </div>;
}

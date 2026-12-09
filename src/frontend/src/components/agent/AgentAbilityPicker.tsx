import { useState } from 'react';
import { Button, Checkbox, Form, Input, Popover, Segmented, Tag } from 'antd';
import { Plus, Search } from 'lucide-react';
import { getMarketplaceSkillDetail, getMarketplaceSkills, installMarketplaceSkill } from '../../api';
import { t } from '../../i18n';
import { useAuthStore } from '../../stores';
import { useAgentStore } from '../../stores/agentStore';
import type { MarketplaceFetchers } from '../../types';
import { CapabilityIcon } from '../catalog/CapabilityIcon';
import { McpMarketplaceModal } from '../catalog/McpMarketplaceModal';
import { PluginMarketplaceModal } from '../catalog/PluginMarketplaceModal';
import { SkillMarketplaceModal } from '../catalog/SkillMarketplaceModal';

const FIELDS = ['skill_ids', 'mcp_server_ids', 'plugin_ids'] as const;
type Field = typeof FIELDS[number];
const LABELS: Record<Field, string> = { skill_ids: t('技能'), mcp_server_ids: t('连接器'), plugin_ids: t('插件') };
const SKILL_MARKET: MarketplaceFetchers = { loadList: getMarketplaceSkills, loadDetail: getMarketplaceSkillDetail, install: installMarketplaceSkill };

/** 智能体能用什么：技能、连接器、插件排成一行，点加号勾选。放在智能体表单里，直接读写这三个字段。 */
export function AgentAbilityPicker() {
  const form = Form.useFormInstance();
  const values: Record<Field, string[]> = { skill_ids: Form.useWatch('skill_ids', form) ?? [], mcp_server_ids: Form.useWatch('mcp_server_ids', form) ?? [], plugin_ids: Form.useWatch('plugin_ids', form) ?? [] };
  const resources = useAgentStore(state => state.availableResources);
  const fetchResources = useAgentStore(state => state.fetchAvailableResources);
  const user = useAuthStore(state => state.authUser);
  const canInstall: Record<Field, boolean> = { skill_ids: user?.can_install_market_skill === true, mcp_server_ids: user?.can_install_market_mcp === true, plugin_ids: user?.can_install_market_plugin === true };
  const [open, setOpen] = useState(false);
  const [field, setField] = useState<Field>('skill_ids');
  const [query, setQuery] = useState('');
  const [market, setMarket] = useState<Field | null>(null);

  // 停用的连接器也能绑，只对这个智能体生效
  const options: Record<Field, Array<{ id: string; name: string; description: string; note?: string }>> = {
    skill_ids: resources?.skills ?? [], plugin_ids: resources?.plugins ?? [],
    mcp_server_ids: (resources?.mcp_servers ?? []).map(server => ({ ...server, note: server.enabled ? undefined : t('停用中') })),
  };
  const set = (target: Field, ids: string[]) => form.setFieldValue(target, ids);
  const installed = async (target: Field, id?: string) => {
    await fetchResources();
    if (id) set(target, [...new Set([...(form.getFieldValue(target) ?? []), id])]);
  };
  const needle = query.trim().toLowerCase();
  const shown = options[field].filter(item => !needle || `${item.name} ${item.description}`.toLowerCase().includes(needle));
  const all = shown.length > 0 && shown.every(item => values[field].includes(item.id));

  const panel = <div className="jx-abilityPicker">
    <Segmented<Field> value={field} onChange={setField} options={FIELDS.map(value => ({ value, label: LABELS[value] }))} />
    <Input autoFocus allowClear prefix={<Search />} placeholder={t('搜索')} aria-label={t('搜索')} value={query} onChange={event => setQuery(event.target.value)} />
    <div>{shown.map(item => <Checkbox key={item.id} checked={values[field].includes(item.id)}
      onChange={event => set(field, event.target.checked ? [...values[field], item.id] : values[field].filter(id => id !== item.id))}>
      <CapabilityIcon name={item.name} />{item.name}{item.note && <small>{item.note}</small>}
    </Checkbox>)}
      {!shown.length && <p>{needle ? t('未找到“{name}”', { name: query.trim() }) : t('暂无可选项')}</p>}</div>
    <footer>
      {shown.length > 0 && <Button type="text" size="small" onClick={() => set(field, all ? values[field].filter(id => !shown.some(item => item.id === id)) : [...new Set([...values[field], ...shown.map(item => item.id)])])}>{all ? t('清空') : t('全选')}</Button>}
      {canInstall[field] && <Button type="text" size="small" onClick={() => { setOpen(false); setMarket(field); }}>{t('从市场安装')}</Button>}
    </footer>
  </div>;

  const count = FIELDS.reduce((total, target) => total + values[target].length, 0);
  return <div className="jx-abilityChips">
    {FIELDS.map(target => <Form.Item key={target} name={target} hidden noStyle><input type="hidden" /></Form.Item>)}
    {FIELDS.flatMap(target => values[target].map(id => {
      const name = options[target].find(item => item.id === id)?.name ?? id;
      return <Tag key={`${target}:${id}`} closable onClose={() => set(target, values[target].filter(item => item !== id))} icon={<CapabilityIcon name={name} size={16} />}>{name}</Tag>;
    }))}
    <Popover trigger="click" arrow={false} placement="bottomLeft" open={open} onOpenChange={next => { setOpen(next); if (!next) setQuery(''); }} content={panel}>
      {count ? <Button type="text" size="small" shape="circle" aria-label={t('添加能力')} icon={<Plus />} /> : <Button size="small" icon={<Plus />}>{t('技能、连接器、插件')}</Button>}
    </Popover>
    <SkillMarketplaceModal open={market === 'skill_ids'} onClose={() => setMarket(null)} fetchers={SKILL_MARKET} scopeLabel={t('加到这个智能体')} onInstalled={result => void installed('skill_ids', result.id)} />
    <McpMarketplaceModal open={market === 'mcp_server_ids'} onClose={() => setMarket(null)} canInstall={canInstall.mcp_server_ids} onInstalled={result => void installed('mcp_server_ids', result.server_id)} />
    <PluginMarketplaceModal open={market === 'plugin_ids'} onClose={() => setMarket(null)} scopeLabel={t('加到这个智能体')} onInstalled={result => void installed('plugin_ids', result.install_id)} />
  </div>;
}

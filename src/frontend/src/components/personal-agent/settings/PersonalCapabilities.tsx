import { useEffect, useRef, useState } from 'react';
import { Button, message, Checkbox, Input, Popover, Tooltip } from 'antd';
import { type CatalogResponse } from '../../../api';
import { useAuthStore } from '../../../stores';
import { canInstallFromMarket } from '../../../utils/marketPermission';
import { personalApi, personalRequest, errorText, type CapabilitySelection, type PersonalAgent, type PersonalCapabilityOptions } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import { ChevronRight, Plus, Search, X } from 'lucide-react';
import { SettingField } from './SettingField';
import { PersonalCapabilityMarkets, type CapabilityField as Field } from './PersonalCapabilityMarkets';

const EMPTY: CapabilitySelection = { skill_ids: [], mcp_ids: [], plugin_ids: [] };

/**
 * What the agent can use. The owner's choice is kept separately from the account's current grants, and every change is
 * saved at once: the server then copies the bound skills and plugins into the agent's workspace.
 */
export function PersonalCapabilities({ agent, name, onChange }: { agent: PersonalAgent; name: string; onChange: () => Promise<void> }) {
  const user = useAuthStore(state => state.authUser);
  const [catalog, setCatalog] = useState<CatalogResponse>();
  const [available, setAvailable] = useState<PersonalCapabilityOptions>();
  const [saved, setSaved] = useState(agent.config);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [market, setMarket] = useState<Field>();
  const [attempt, setAttempt] = useState(0);
  const selection = saved.capability_selection || EMPTY;
  const sync = saved.capability_sync;
  // A refreshed view from the parent replaces what this page last heard from the server.
  const { capability_selection: viewSelection, capability_sync: viewSync } = agent.config;
  const config = useRef(agent.config);
  config.current = agent.config;
  useEffect(() => { setSaved(config.current); }, [viewSelection, viewSync]);

  useEffect(() => {
    const controller = new AbortController();
    void Promise.all([
      personalApi.capabilities(controller.signal),
      personalRequest<CatalogResponse>('/v1/catalog', { signal: controller.signal }).catch(() => undefined),
    ]).then(([options, names]) => {
      if (controller.signal.aborted) return;
      setAvailable(options); setCatalog(names); setError('');
    }).catch(exc => { if (!controller.signal.aborted) setError(errorText(exc)); });
    return () => controller.abort();
  }, [attempt]);

  async function persist(next: CapabilitySelection, done: string) {
    setBusy(true); setError('');
    try {
      const updated = await personalApi.settings(next);
      setSaved(updated.config);
      void onChange();
      if (updated.config.capability_sync?.status !== 'failed') message.success(done);
    } catch (exc) { setError(errorText(exc)); }
    finally { setBusy(false); }
  }
  const toggle = (field: Field) => (id: string, on: boolean) =>
    void persist({ ...selection, [field]: on ? [...selection[field], id] : selection[field].filter(item => item !== id) }, t('下个任务生效'));

  /** A market import binds the item at once, so it is copied into the workspace like any other change. */
  async function imported(field: Field, id?: string) {
    try {
      const options = await personalApi.capabilities();
      setAvailable(options);
      const allowed = field === 'plugin_ids' ? options.plugins.map(item => item.id) : options[field];
      if (!id || !allowed.includes(id)) { setError(t('已添加到账号，请先在能力中心启用')); return; }
      await persist({ ...selection, [field]: [...new Set([...selection[field], id])] }, t('已添加，下个任务生效'));
    } catch (exc) { setError(errorText(exc)); }
  }

  const named = (ids: string[], names?: { id: string; name: string }[]): CapabilityItem[] => ids.map(id => ({ id, name: names?.find(item => item.id === id)?.name || id }));
  const own = new Set((sync?.skipped || []).filter(item => item.reason === 'name_taken').map(item => item.id));
  const fields: { field: Field; kind: string; options: CapabilityItem[]; names?: { id: string; name: string }[] }[] = [
    { field: 'skill_ids', kind: t('技能'), options: named(available?.skill_ids || [], catalog?.skills), names: catalog?.skills },
    { field: 'plugin_ids', kind: t('插件'), options: available?.plugins || [], names: available?.plugins },
    { field: 'mcp_ids', kind: t('工具'), options: named(available?.mcp_ids || [], catalog?.mcp), names: catalog?.mcp },
  ];
  const failed = error || (sync?.status === 'failed' ? t('同步到工作区失败：{reason}', { reason: sync.error || t('未知原因') }) : '');
  return <div className="pa-set-group" title={sync?.status === 'ok' ? t('已于 {time} 同步到 {name} 的工作区', { time: when(sync.synced_at, true), name }) : undefined}>
    {fields.map(({ field, kind, options, names }) => <CapabilityField key={field} kind={kind} disabled={!available || busy} options={options} onToggle={toggle(field)}
      selected={named(available ? selection[field] : [], names).map(item => ({ ...item, note: own.has(item.id) ? t('使用 {name} 自带的版本', { name }) : options.some(option => option.id === item.id) ? undefined : t('暂不可用') }))}
      onMarket={canInstallFromMarket(user, field) ? () => setMarket(field) : undefined} />)}
    {failed && <div className="pa-note" role="alert"><span className="pa-error">{failed}</span>
      <Button size="small" loading={busy} onClick={() => error ? setAttempt(value => value + 1) : void persist(selection, t('同步完成'))}>{error ? t('重试') : t('重新同步')}</Button></div>}
    <PersonalCapabilityMarkets market={market} onClose={() => setMarket(undefined)} onImported={(field, id) => void imported(field, id)} />
  </div>;
}

interface CapabilityItem { id: string; name: string; /** Why it is not simply in use, in small grey type. */ note?: string }

interface CapabilityFieldProps {
  kind: string;
  selected: CapabilityItem[];
  options: CapabilityItem[];
  disabled: boolean;
  onToggle: (id: string, on: boolean) => void;
  onMarket?: () => void;
}

/** One kind of capability: what the agent has, and a list to tick more from. A tick takes effect at once. */
function CapabilityField({ kind, selected, options, disabled, onToggle, onMarket }: CapabilityFieldProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const text = query.trim().toLowerCase();
  const found = options.filter(item => item.name.toLowerCase().includes(text));
  const has = new Set(selected.map(item => item.id));
  return <SettingField label={kind}>
    <span className="pa-chips">
      {selected.map(item => <Tooltip key={item.id} title={item.note}><span className={'pa-chip' + (item.note ? ' is-noted' : '')}>{item.name}
        <button type="button" className="pa-bare" aria-label={t('移除 {name}', { name: item.name })} disabled={disabled} onClick={() => onToggle(item.id, false)}><X /></button></span></Tooltip>)}
      <Popover trigger="click" placement="bottomLeft" arrow={false} open={open} onOpenChange={value => { setOpen(value); if (!value) setQuery(''); }} content={<div className="pa-picker">
        <Input autoFocus variant="borderless" prefix={<Search />} aria-label={t('搜索{kind}', { kind })} placeholder={t('搜索{kind}', { kind })} value={query} onChange={event => setQuery(event.target.value)} />
        <div className="pa-picker-list">{found.map(item => <Checkbox key={item.id} checked={has.has(item.id)} disabled={disabled} onChange={event => onToggle(item.id, event.target.checked)}>{item.name}</Checkbox>)}
          {!found.length && <p className="pa-muted">{text ? t('未找到') : t('暂无可添加的{kind}', { kind })}</p>}</div>
        {onMarket && <Button type="text" block onClick={() => { setOpen(false); onMarket(); }}><span>{t('从市场找')}</span><ChevronRight /></Button>}
      </div>}>
        <Button type="text" size="small" icon={<Plus />} disabled={disabled} aria-label={t('添加{kind}', { kind })}>{t('添加')}</Button>
      </Popover>
    </span>
  </SettingField>;
}

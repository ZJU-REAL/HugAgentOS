import { useState } from 'react';
import { Button, Checkbox, Input, Popover, Tooltip } from 'antd';
import { ChevronRight, Plus, Search, X } from 'lucide-react';
import { t } from '../../../i18n';
import { SettingField } from './SettingField';

export interface CapabilityItem { id: string; name: string; /** Why it is not simply in use, in small grey type. */ note?: string }

interface CapabilityFieldProps {
  kind: string;
  selected: CapabilityItem[];
  options: CapabilityItem[];
  disabled: boolean;
  onToggle: (id: string, on: boolean) => void;
  onMarket?: () => void;
}

/** One kind of capability: what the agent has, and a list to tick more from. A tick takes effect at once. */
export function CapabilityField({ kind, selected, options, disabled, onToggle, onMarket }: CapabilityFieldProps) {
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

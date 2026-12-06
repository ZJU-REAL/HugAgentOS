import { useState } from 'react';
import { Checkbox, Input, Popover, Tag } from 'antd';
import { Plus, Search } from 'lucide-react';
import { t } from '../../i18n';
import { IconButton } from '../ui';

export interface CapabilityChoice { value: string; label: string; description?: string }

interface CapabilityPickerProps {
  /** 这一行是什么：技能、连接器…… */
  label: string;
  options: CapabilityChoice[];
  /** 市场里还没安装的，保存时自动安装 */
  market?: CapabilityChoice[];
  value?: string[];
  onChange?: (value: string[]) => void;
}

/** 选一组能力：已选的排成一行，点加号在原地搜索和勾选。可以直接放进 Form.Item。 */
export function CapabilityPicker({ label, options, market = [], value = [], onChange }: CapabilityPickerProps) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const keyword = query.trim().toLowerCase();
  const matches = (item: CapabilityChoice) => `${item.label} ${item.description ?? ''}`.toLowerCase().includes(keyword);
  const groups = [{ title: '', items: options.filter(matches) }, { title: t('市场'), items: market.filter(matches) }].filter(group => group.items.length);
  const nameOf = (id: string) => [...options, ...market].find(item => item.value === id)?.label ?? id.replace(/^market:/, '');
  const toggle = (id: string, on: boolean) => onChange?.(on ? [...value, id] : value.filter(item => item !== id));

  const menu = <div className="jx-capPicker">
    <Input variant="borderless" autoFocus allowClear prefix={<Search />} value={query} placeholder={t('搜索')} aria-label={t('搜索{name}', { name: label })}
      onChange={event => setQuery(event.target.value)} />
    <div className="jx-capPickerList">
      {groups.map(group => <div key={group.title}>
        {group.title && <h3>{group.title}</h3>}
        {group.items.map(item => <Checkbox key={item.value} checked={value.includes(item.value)} title={item.description}
          onChange={event => toggle(item.value, event.target.checked)}>{item.label}</Checkbox>)}
      </div>)}
      {groups.length === 0 && <p>{keyword ? t('未找到“{name}”', { name: query.trim() }) : t('暂无可选{name}', { name: label })}</p>}
    </div>
  </div>;
  return <div className="jx-capChips">
    {value.map(id => <Tag key={id} closable onClose={() => toggle(id, false)}>{nameOf(id)}</Tag>)}
    <Popover trigger="click" arrow={false} placement="bottomLeft" open={open} content={menu}
      onOpenChange={next => { setOpen(next); if (!next) setQuery(''); }}>
      <IconButton label={t('添加{name}', { name: label })} icon={<Plus />} active={open} />
    </Popover>
  </div>;
}

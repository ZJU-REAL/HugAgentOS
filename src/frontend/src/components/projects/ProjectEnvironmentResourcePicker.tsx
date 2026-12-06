import { useState } from 'react';
import { Button, Checkbox, Input, Popover, Tooltip } from 'antd';
import { Plus, Search, X } from 'lucide-react';
import type { EnvironmentField, EnvironmentOptions, EnvironmentPreview } from '../../api/projectEnvironment';
import { IconButton, List, Row, Section } from '../ui';
import { t } from '../../i18n';

const LABELS: Record<EnvironmentField, string> = { agent_ids: t('智能体'), skill_ids: t('技能'), mcp_ids: t('连接器'), plugin_ids: t('插件') };

export default function ProjectEnvironmentResourcePicker({ field, value, options = [], dependencies, unavailable = [], disabled, onChange, onMarket }: {
  field: EnvironmentField;
  value: string[];
  options?: EnvironmentOptions[EnvironmentField];
  dependencies: EnvironmentPreview['dependencies'];
  unavailable?: EnvironmentPreview['unavailable'];
  disabled?: boolean;
  onChange: (ids: string[]) => void;
  /** 没有从市场安装的权限时不传 */
  onMarket?: () => void;
}) {
  const [keyword, setKeyword] = useState('');
  const label = LABELS[field];
  const requiredBy = new Map(dependencies.filter(item => item.kind === field).map(item => [item.id, item]));
  // 被别的能力带进来的不写进选择：去掉上级后它会自己消失。
  const selected = [...new Set([...value, ...requiredBy.keys()])];
  const names = new Map(options.map(item => [item.id, item.name]));
  const broken = new Set(unavailable.filter(item => item.kind === field).map(item => item.id));
  const word = keyword.trim().toLowerCase();
  const picker = <div className="jx-pickList">
    {options.length > 0 && <Input variant="borderless" prefix={<Search />} value={keyword} placeholder={t('搜索')} aria-label={t('搜索{kind}', { kind: label })} onChange={event => setKeyword(event.target.value)} />}
    <div className="jx-pickList-scroll">{options.filter(item => item.name.toLowerCase().includes(word)).map(item => {
      const parent = requiredBy.get(item.id);
      return <Tooltip key={item.id} title={parent && t('被“{name}”依赖，无法移除', { name: parent.required_by })}><span>
        <Checkbox checked={selected.includes(item.id)} disabled={!!parent} onChange={event => onChange(event.target.checked ? [...value, item.id] : value.filter(id => id !== item.id))}>{item.name}</Checkbox>
      </span></Tooltip>;
    })}</div>
    {onMarket && <Button type="text" block onClick={onMarket}>{t('从市场获取')}</Button>}
    {!options.length && !onMarket && <span>{t('暂无可添加项')}</span>}
  </div>;
  return <Section className="jx-projectEnvironment-resource" title={label} extra={!disabled && <Popover trigger="click" placement="bottomRight" arrow={false} styles={{ container: { padding: 6 } }} content={picker}>
    <IconButton label={t('添加{kind}', { kind: label })} icon={<Plus />} />
  </Popover>}>
    <List>{selected.map(id => {
      const parent = requiredBy.get(id);
      const name = names.get(id) || parent?.name || id;
      return <Row key={id} title={name} muted={broken.has(id)} end={broken.has(id) ? t('不可用') : parent && t('被{name}依赖', { name: parent.required_by })}
        actions={!parent && !disabled ? <IconButton label={t('移除{name}', { name })} icon={<X />} onClick={() => onChange(value.filter(item => item !== id))} /> : undefined} />;
    })}</List>
  </Section>;
}

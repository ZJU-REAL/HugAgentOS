import { Checkbox, Form, InputNumber, Segmented, Input, Popover, Tag } from 'antd';
import { type ReactNode, useState } from 'react';
import { t } from '../../i18n';
import { Plus, Search } from 'lucide-react';
import { IconButton } from '../ui';
import { type ChatModeCapabilities } from './chatModeForm';
import { CHAT_MODE_EFFORT_OPTIONS } from '../../constants/chat';

function Line({ label, children }: { label: string; children: ReactNode }) {
  return <div className="jx-modeLine"><span>{label}</span><div>{children}</div></div>;
}

/**
 * 模式的能力范围，个人模式（设置）和官方模式（后台）共用，放在编辑器的 `<Form>` 里。
 * 字段一直挂载，收起的内容也会随表单一起提交。
 */
export function ChatModeCapabilityFields({ capabilities }: { capabilities: ChatModeCapabilities }) {
  const restricted = Form.useWatch('tool_scope') === 'restricted';
  const picks = [
    { name: 'skill_ids', label: t('技能'), options: capabilities.skills, market: capabilities.marketSkills },
    { name: 'mcp_server_ids', label: t('连接器'), options: capabilities.mcp },
    { name: 'agent_ids', label: t('智能体'), options: capabilities.agents, market: capabilities.marketAgents },
    { name: 'plugin_ids', label: t('插件'), options: capabilities.plugins, market: capabilities.marketPlugins },
  ];
  return <div className="jx-modeFields">
    <Line label={t('思考强度')}>
      <Form.Item name="default_effort" noStyle><Segmented options={CHAT_MODE_EFFORT_OPTIONS.map(option => ({ ...option, label: t(option.label) }))} /></Form.Item>
      <Form.Item name="effort_locked" valuePropName="checked" noStyle><Checkbox>{t('对话中不可修改')}</Checkbox></Form.Item>
    </Line>
    <Line label={t('可用能力')}>
      <Form.Item name="tool_scope" noStyle><Segmented options={[{ value: 'all', label: t('全部') }, { value: 'restricted', label: t('指定') }]} /></Form.Item>
    </Line>
    <div hidden={!restricted}>
      {picks.map(pick => <Line key={pick.name} label={pick.label}>
        <Form.Item name={pick.name} noStyle>
          <CapabilityPicker label={pick.label} options={pick.options}
            market={pick.market?.map(item => ({ value: item.id, label: item.name || item.id, description: item.description }))} />
        </Form.Item>
      </Line>)}
      <Line label={t('限制')}>
        <span className="jx-modeIters">{t('最多执行')}<Form.Item name="max_iters" noStyle><InputNumber min={2} controls={false} placeholder={t('不限')} /></Form.Item>{t('轮')}</span>
        <Form.Item name="manual_invoke_enabled" valuePropName="checked" noStyle><Checkbox>{t('允许临时调用其他能力')}</Checkbox></Form.Item>
        <Form.Item name="code_exec_enabled" valuePropName="checked" noStyle><Checkbox>{t('允许运行代码')}</Checkbox></Form.Item>
      </Line>
    </div>
  </div>;
}

interface CapabilityChoice { value: string; label: string; description?: string }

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
function CapabilityPicker({ label, options, market = [], value = [], onChange }: CapabilityPickerProps) {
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

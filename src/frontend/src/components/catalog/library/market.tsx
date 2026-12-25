import { useState } from 'react';
import { Button, Form, Input, Modal } from 'antd';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { t } from '../../../i18n';
import { stripMarkdown } from '../../../utils/markdown';
import { AskCard, Blank } from '../../ui';
import { CapabilityLibrary } from './CapabilityLibrary';
import { useLibrarySelection } from './selection';
import { useMarketGroups, type MarketSource } from './useMarket';

interface CredentialField { key: string; label?: string; required?: boolean; placeholder?: string; help?: string }
interface CredentialsCardProps { title: string; fields: CredentialField[]; busy: boolean; okText?: string; onSubmit: (values: Record<string, string>) => void; onCancel: () => void }

export function CredentialsCard({ title, fields, busy, okText = t('安装'), onSubmit, onCancel }: CredentialsCardProps) {
  const [form] = Form.useForm<Record<string, string>>();
  const submit = (values: Record<string, string>) => onSubmit(Object.fromEntries(Object.entries(values).map(([key, value]) => [key, (value || '').trim()]).filter(([, value]) => value)));
  return <AskCard title={title} actions={<>
    <Button type="primary" size="small" loading={busy} onClick={form.submit}>{okText}</Button>
    <Button type="text" size="small" onClick={onCancel}>{t('取消')}</Button>
  </>}>
    <Form form={form} layout="vertical" className="jx-libForm" onFinish={submit}>
      {fields.map((field, index) => {
        const label = field.label || field.key;
        return <Form.Item key={field.key} name={field.key} label={field.required ? label : t('{name}（选填）', { name: label })} tooltip={field.help} className="is-full"
          rules={field.required ? [{ required: true, whitespace: true, message: t('请填写{label}', { label }) }] : []}>
          <Input.Password autoFocus={index === 0} autoComplete="new-password" placeholder={field.placeholder} />
        </Form.Item>;
      })}
    </Form>
  </AskCard>;
}

interface Tool { name: string; description?: string; inputSchema?: unknown }
const FOLD = 5;

function parametersOf(tool: Tool): Array<{ name: string; text: string }> {
  const schema = tool.inputSchema as { properties?: Record<string, { description?: string; type?: string }>; required?: string[] } | undefined;
  return Object.entries(schema?.properties ?? {}).map(([name, value]) => ({
    name,
    text: [value?.description || value?.type, schema?.required?.includes(name) ? '' : t('可以不填')].filter(Boolean).join(t('，')),
  }));
}

export function ToolList({ tools, all }: { tools: Tool[]; all?: boolean }) {
  const [unfolded, setUnfolded] = useState(false);
  const [opened, setOpened] = useState<string | null>(null);
  const shown = all || unfolded || tools.length <= FOLD + 1 ? tools : tools.slice(0, FOLD);
  return <div className="jx-libTools">
    <ul>{shown.map(tool => {
      const open = opened === tool.name;
      const parameters = open ? parametersOf(tool) : [];
      const description = stripMarkdown(tool.description);
      return <li key={tool.name} className={open ? 'is-open' : undefined}>
        <button type="button" className="jx-libTool" aria-expanded={open} onClick={() => setOpened(open ? null : tool.name)}>
          <span title={tool.name}>{tool.name}</span>{description && <small>{description}</small>}
        </button>
        {parameters.length > 0 && <dl>{parameters.map(item => <div key={item.name}><dt>{item.name}</dt><dd>{item.text}</dd></div>)}</dl>}
      </li>;
    })}</ul>
    {shown.length < tools.length && <Button type="text" size="small" icon={<ChevronRight />} iconPlacement="end" onClick={() => setUnfolded(true)}>{t('还有 {n} 个', { n: tools.length - shown.length })}</Button>}
    {unfolded && !all && <Button type="text" size="small" icon={<ChevronDown />} iconPlacement="end" onClick={() => setUnfolded(false)}>{t('收起')}</Button>}
  </div>;
}

export function DetailError({ reason, onRetry }: { reason?: string; onRetry: () => void }) {
  return reason ? <AskCard title={reason} actions={<Button type="primary" size="small" onClick={onRetry}>{t('重试')}</Button>} /> : null;
}

export function MarketDialog({ open, title, source, onClose }: { open: boolean; title: string; source: MarketSource; onClose: () => void }) {
  return <Modal open={open} onCancel={onClose} footer={null} width={960} centered destroyOnHidden aria-label={title} className="jx-libDialog">
    <MarketPane title={title} source={source} />
  </Modal>;
}

function MarketPane({ title, source }: { title: string; source: MarketSource }) {
  const [query, setQuery] = useState('');
  const { groups, filter } = useMarketGroups(source, query);
  const selection = useLibrarySelection(groups);
  return <>
    <CapabilityLibrary title={title} filter={filter} actions={source.batch?.head} checks={source.batch?.checks} search={{ value: query, onChange: setQuery }} groups={groups} selection={selection}
      loading={source.loading} error={source.error} onRetry={() => void source.reload()}
      empty={<Blank title={query ? t('未找到“{name}”', { name: query }) : t('市场暂无内容')} />}>
      {source.batch ? source.batch.detail : selection.id && source.detail(selection.id)}
    </CapabilityLibrary>
    {source.dialogs}
  </>;
}

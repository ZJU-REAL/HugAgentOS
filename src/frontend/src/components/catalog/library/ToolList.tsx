import { useState } from 'react';
import { Button } from 'antd';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { t } from '../../../i18n';
import { stripMarkdown } from '../../../utils/markdown';

interface Tool { name: string; description?: string; inputSchema?: unknown }
interface Parameter { name: string; text: string }

const FOLD = 5;

function parametersOf(tool: Tool): Parameter[] {
  const schema = tool.inputSchema as { properties?: Record<string, { description?: string; type?: string }>; required?: string[] } | undefined;
  return Object.entries(schema?.properties ?? {}).map(([name, value]) => ({
    name,
    text: [value?.description || value?.type, schema?.required?.includes(name) ? '' : t('可以不填')].filter(Boolean).join(t('，')),
  }));
}

/** 连接器能做的事：一行一个工具，点开看完整说明和参数；超过五个先收起。 */
export function ToolList({ tools, all }: { tools: Tool[]; all?: boolean }) {
  const [unfolded, setUnfolded] = useState(false);
  const [opened, setOpened] = useState<string | null>(null);
  const shown = all || unfolded || tools.length <= FOLD + 1 ? tools : tools.slice(0, FOLD);
  return <div className="jx-libTools">
    {shown.map(tool => {
      const open = opened === tool.name;
      const parameters = open ? parametersOf(tool) : [];
      return <div key={tool.name} className={open ? 'is-open' : undefined}>
        <button type="button" className="jx-libTool" aria-expanded={open} onClick={() => setOpened(open ? null : tool.name)}>
          <span>{tool.name}</span><small>{stripMarkdown(tool.description)}</small>
        </button>
        {parameters.length > 0 && <dl>{parameters.map(item => <div key={item.name}><dt>{item.name}</dt><dd>{item.text}</dd></div>)}</dl>}
      </div>;
    })}
    {shown.length < tools.length && <Button type="text" size="small" icon={<ChevronRight />} iconPlacement="end" onClick={() => setUnfolded(true)}>{t('还有 {n} 个', { n: tools.length - shown.length })}</Button>}
    {unfolded && !all && <Button type="text" size="small" icon={<ChevronDown />} iconPlacement="end" onClick={() => setUnfolded(false)}>{t('收起')}</Button>}
  </div>;
}

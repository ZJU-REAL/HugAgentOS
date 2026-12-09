import { useState } from 'react';
import { Button, Segmented } from 'antd';
import { ChevronRight } from 'lucide-react';
import { LibraryDetail } from '../catalog/library';
import { t } from '../../i18n';
import type { AssembledPreview, PromptPart } from './promptTypes';
import { copyWithFeedback } from '../../utils/clipboard';

const SCENES: Record<string, string> = { project: t('打开项目时'), project_instructions: t('项目里有说明时'), project_missing: t('找不到项目时'), windows: t('在 Windows 上') };

interface PromptPreviewProps { title: string; dirty: boolean; parts: PromptPart[]; assembled?: AssembledPreview; onBack: () => void }

/** 智能体实际读到的内容。 */
export function PromptPreview({ title, dirty, parts, assembled, onBack }: PromptPreviewProps) {
  const [tab, setTab] = useState<'prompt' | 'tool' | 'parts'>('prompt');
  const [open, setOpen] = useState<string | null>(null);
  const text = assembled ? (tab === 'tool' ? assembled.bash_tool : assembled.prompt) : parts.map(part => part.content).join('\n\n');
  const copy = () => void copyWithFeedback(tab === 'parts' && assembled ? Object.values(assembled.conditional_parts).join('\n\n') : text);
  return <LibraryDetail title={title} onBack={onBack} actions={<><Button size="small" onClick={copy}>{t('复制')}</Button><span className="jx-promptNote">{dirty && t('未保存，')}{t('{n} 字', { n: text.length.toLocaleString() })}</span></>}>
    {assembled ? <>
      <Segmented className="jx-promptTabs" value={tab} onChange={setTab} options={[{ value: 'prompt', label: t('系统提示词') }, { value: 'tool', label: t('工具说明') }, { value: 'parts', label: t('按场景加入') }]} />
      {tab !== 'parts' ? <pre className="jx-promptText">{text}</pre> : Object.entries(assembled.conditional_parts).map(([key, value]) => <div key={key} className="jx-promptScene">
        <button type="button" className="jx-promptOff" aria-expanded={open === key} onClick={() => setOpen(open === key ? null : key)}>{SCENES[key] ?? key}<ChevronRight /></button>{open === key && <pre className="jx-promptText">{value}</pre>}</div>)}
      <span className="jx-promptNote">{assembled.environment_source === 'local_host' ? t('环境信息来自这台电脑') : t('环境信息由用户的桌面端填写')}{assembled.preview_mode !== 'runtime' && t('，不含当前对话的技能和连接器')}</span>
    </> : parts.map(part => <section key={part.part_id} className="jx-promptSection"><h2>{part.display_name}</h2><pre className="jx-promptText">{part.content}</pre></section>)}
  </LibraryDetail>;
}

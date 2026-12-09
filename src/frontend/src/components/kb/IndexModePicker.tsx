import { Checkbox, Input, Segmented } from 'antd';
import { t } from '../../i18n';
import type { KBIndexMode, WikiGranularity } from '../../types';

interface IndexModePickerProps {
  value: KBIndexMode[];
  onChange: (modes: KBIndexMode[]) => void;
  granularity: WikiGranularity;
  onGranularityChange: (granularity: WikiGranularity) => void;
  extractionInstructions: string;
  onExtractionInstructionsChange: (value: string) => void;
  contentInstructions: string;
  onContentInstructionsChange: (value: string) => void;
  disabled?: boolean;
}

const MODES: Array<{ mode: KBIndexMode; label: string; note?: string }> = [
  { mode: 'rag', label: t('检索原文') },
  { mode: 'wiki', label: t('生成 Wiki'), note: t('消耗模型用量') },
];
const GRANULARITY: Array<{ value: WikiGranularity; label: string }> = [
  { value: 'focused', label: t('核心主题') },
  { value: 'standard', label: t('常用概念') },
  { value: 'exhaustive', label: t('全部术语') },
];

/** 知识库用来做什么：检索、整理成 Wiki，至少选一个。平台和后台共用。 */
export default function IndexModePicker({ value, onChange, granularity, onGranularityChange, extractionInstructions, onExtractionInstructionsChange,
  contentInstructions, onContentInstructionsChange, disabled }: IndexModePickerProps) {
  const toggle = (mode: KBIndexMode, checked: boolean) => {
    const next = checked ? [...value, mode] : value.filter(item => item !== mode);
    onChange(next.length ? next : ['rag']);
  };
  return <div className="jx-kbModes">
    {MODES.map(({ mode, label, note }) => <Checkbox key={mode} checked={value.includes(mode)} disabled={disabled} onChange={event => toggle(mode, event.target.checked)}>
      {label}{note && <small>{note}</small>}
    </Checkbox>)}
    {value.includes('wiki') && <>
      {!value.includes('rag') && <p>{t('对话中无法检索该知识库的原文')}</p>}
      <span>{t('抽取范围')}</span>
      <Segmented size="small" block disabled={disabled} value={granularity} options={GRANULARITY} onChange={onGranularityChange} />
      <label><span>{t('抽取重点')}</span><Input.TextArea value={extractionInstructions} autoSize={{ minRows: 1, maxRows: 4 }} maxLength={4000} disabled={disabled}
        onChange={event => onExtractionInstructionsChange(event.target.value)} /></label>
      <label><span>{t('页面要求')}</span><Input.TextArea value={contentInstructions} autoSize={{ minRows: 1, maxRows: 4 }} maxLength={4000} disabled={disabled}
        onChange={event => onContentInstructionsChange(event.target.value)} /></label>
    </>}
  </div>;
}

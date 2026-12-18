import { Input, InputNumber, Select, Switch, Tooltip } from 'antd';
import type { ReactNode } from 'react';
import { t } from '../../i18n';
import { CHUNK_METHOD_OPTIONS } from '../../constants/knowledge';

export interface IndexingConfigValues {
  chunkMethod: string;
  setChunkMethod: (v: string) => void;
  parentChildIndexing: boolean;
  setParentChildIndexing: (v: boolean) => void;
  parentChunkSize: number;
  setParentChunkSize: (v: number) => void;
  childChunkSize: number;
  setChildChunkSize: (v: number) => void;
  overlapTokens: number;
  setOverlapTokens: (v: number) => void;
  autoKeywordsCount: number;
  setAutoKeywordsCount: (v: number) => void;
  autoQuestionsCount: number;
  setAutoQuestionsCount: (v: number) => void;
  separators: string;
  setSeparators: (v: string) => void;
  childSeparators: string;
  setChildSeparators: (v: string) => void;
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="jx-kbField"><span>{label}</span>{children}</label>;
}

/** 怎么分块：一行一项，名称在左，控件在右。平台和后台共用。 */
export function IndexingConfigFields({ s }: { s: IndexingConfigValues }) {
  const nested = s.parentChildIndexing;
  return <div className="jx-kbFields">
    <Field label={t('资料类型')}><Select value={s.chunkMethod} onChange={s.setChunkMethod} options={CHUNK_METHOD_OPTIONS} popupMatchSelectWidth={false} /></Field>
    <Field label={t('父子分块')}><Switch size="small" checked={nested} onChange={s.setParentChildIndexing} /></Field>
    <Field label={nested ? t('父块大小（token）') : t('块大小（token）')}><InputNumber min={256} max={4096} step={128} value={s.parentChunkSize} onChange={value => s.setParentChunkSize(value ?? 1024)} /></Field>
    {nested && <Field label={t('子块大小（token）')}><InputNumber min={64} max={512} step={32} value={s.childChunkSize} onChange={value => s.setChildChunkSize(value ?? 128)} /></Field>}
    {nested && <Field label={t('重叠（token）')}><InputNumber min={0} max={100} value={s.overlapTokens} onChange={value => s.setOverlapTokens(value ?? 20)} /></Field>}
    <Field label={t('自动关键词数')}><InputNumber min={0} max={10} value={s.autoKeywordsCount} onChange={value => s.setAutoKeywordsCount(value ?? 0)} /></Field>
    <Field label={t('自动问题数')}><InputNumber min={0} max={10} value={s.autoQuestionsCount} onChange={value => s.setAutoQuestionsCount(value ?? 0)} /></Field>
    <Tooltip title={t('每行一个分隔符，\\n 表示换行，留空使用默认值')}><div className="jx-kbSeparators">
      <label><span>{nested ? t('父块分隔符') : t('分隔符')}</span><Input.TextArea value={s.separators} autoSize={{ minRows: 1, maxRows: 4 }} spellCheck={false} placeholder="\n\n" onChange={event => s.setSeparators(event.target.value)} /></label>
      {nested && <label><span>{t('子块分隔符')}</span><Input.TextArea value={s.childSeparators} autoSize={{ minRows: 1, maxRows: 4 }} spellCheck={false} placeholder="\n" onChange={event => s.setChildSeparators(event.target.value)} /></label>}
    </div></Tooltip>
  </div>;
}

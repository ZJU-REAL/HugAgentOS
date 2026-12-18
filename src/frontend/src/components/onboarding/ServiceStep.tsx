import { useState } from 'react';
import { Button, Checkbox, Input, Segmented, Select } from 'antd';
import { testMyServiceConfig, updateMyServiceConfigs, type ServiceConfigGroup } from '../../api';
import { t } from '../../i18n';
import { getInternetSearchEngineMeta } from '../../utils/internetSearchConfig';
import { valueIn } from './serviceSummary';
import { INTERNET_SEARCH_ENGINES, PARSE_METHODS } from '../../constants/settings';

const LANGUAGES = [{ value: 'ch', label: t('中文') }, { value: 'en', label: t('英文') }, { value: 'japan', label: t('日文') }, { value: 'korean', label: t('韩文') }];

const isMask = (value: string) => value.includes('****');

/** 联网搜索和文件解析：改过的值先保存再测试，通过后进入下一步；也可以跳过。 */
export function ServiceStep({ group, onDone, onSkip }: { group: ServiceConfigGroup; onDone: () => Promise<void>; onSkip: () => void }) {
  const [edited, setEdited] = useState<Record<string, string>>({});
  const [testing, setTesting] = useState(false);
  const [problem, setProblem] = useState('');
  const stored = (key: string) => valueIn(group, key);
  const value = (key: string) => edited[key] ?? (isMask(stored(key)) ? '' : stored(key));
  const change = (key: string, next: string) => { setProblem(''); setEdited(previous => ({ ...previous, [key]: next })); };

  const search = group.group_key === 'internet_search';
  const engine = getInternetSearchEngineMeta(value('internet_search.engine'));
  const mainKey = search ? engine.apiKeyConfigKey : 'file_parser.api_url';
  const ready = !!value(mainKey) || isMask(stored(mainKey));

  const test = async () => {
    setTesting(true);
    setProblem('');
    try {
      const items = Object.entries(edited).map(([key, next]) => ({ key, value: next }));
      if (items.length) await updateMyServiceConfigs(items);
      const result = await testMyServiceConfig(group.group_key);
      if (result.success) await onDone();
      else setProblem(result.error || t('连接失败，请检查后重试'));
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setTesting(false);
    }
  };
  const flag = (key: string, label: string) => <Checkbox checked={(value(key) || 'true') === 'true'} onChange={event => change(key, String(event.target.checked))}>{label}</Checkbox>;

  return <div className="jx-setupForm">
    {search
      ? <div className="jx-fieldGrid">
        <label><span>{t('搜索服务')}</span><Select value={engine.value} onChange={next => change('internet_search.engine', next)}
          options={INTERNET_SEARCH_ENGINES.map(item => ({ value: item.value, label: t(item.label) }))} /></label>
        <label><span>{t(engine.apiKeyLabel)}</span><Input.Password value={value(mainKey)} autoComplete="new-password"
          placeholder={isMask(stored(mainKey)) ? t('留空则保留原密钥') : undefined} onChange={event => change(mainKey, event.target.value)} /></label>
      </div>
      : <>
        <Input value={value(mainKey)} status={problem ? 'error' : undefined} aria-label={t('接口地址')} placeholder="http://parser.example.com"
          onChange={event => change(mainKey, event.target.value)} />
        <div className="jx-modeLine"><span>{t('解析方式')}</span><div>
          <Segmented value={value('file_parser.parse_method') || 'auto'} onChange={next => change('file_parser.parse_method', next)}
            options={Object.entries(PARSE_METHODS).map(([key, label]) => ({ value: key, label }))} />
          <Select value={value('file_parser.lang_list') || 'ch'} aria-label={t('OCR 语言')} popupMatchSelectWidth={false} onChange={next => change('file_parser.lang_list', next)}
            options={LANGUAGES.some(item => item.value === (value('file_parser.lang_list') || 'ch')) ? LANGUAGES : [...LANGUAGES, { value: value('file_parser.lang_list'), label: value('file_parser.lang_list') }]} />
        </div></div>
        <div className="jx-modeLine"><span>{t('识别')}</span><div>{flag('file_parser.formula_enable', t('公式'))}{flag('file_parser.table_enable', t('表格'))}</div></div>
      </>}
    {problem && <span className="jx-setError" role="alert">{problem}</span>}
    <div className="jx-setInline">
      <Button type="primary" disabled={!ready} loading={testing} onClick={() => void test()}>{t('测试并继续')}</Button>
      <Button type="text" disabled={testing} onClick={onSkip}>{t('跳过')}</Button>
    </div>
  </div>;
}

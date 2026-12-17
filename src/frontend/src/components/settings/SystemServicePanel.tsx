import { useCallback, useEffect, useState } from 'react';
import { Button, Input, Segmented, Select, Switch, message } from 'antd';
import { RefreshCw } from 'lucide-react';
import { getMyServiceConfigs, testMyServiceConfig, updateMyServiceConfigs, type ServiceConfigGroup, type ServiceConfigItem } from '../../api';
import { t } from '../../i18n';
import { isInternetSearchConfigVisible } from '../../utils/internetSearchConfig';
import { Blank, IconButton, Page } from '../ui';
import { SetRow } from './SetRow';
import { INTERNET_SEARCH_ENGINES } from '../../constants/settings';

const PARSE_METHODS = [{ value: 'auto', label: t('自动') }, { value: 'ocr', label: 'OCR' }, { value: 'txt', label: t('文本') }];
const BOOLEAN_KEYS = new Set(['file_parser.formula_enable', 'file_parser.table_enable', 'sandbox.code_capability_enable']);

function isBoolean(item: ServiceConfigItem): boolean {
  const value = (item.config_value ?? '').trim().toLowerCase();
  return BOOLEAN_KEYS.has(item.config_key) || value === 'true' || value === 'false';
}

function ValueField({ item, value, onChange }: { item: ServiceConfigItem; value: string; onChange: (value: string) => void }) {
  const label = t(item.display_name);
  if (item.config_key === 'internet_search.engine') {
    return <Select value={value || undefined} aria-label={label} popupMatchSelectWidth={false} onChange={onChange}
      options={INTERNET_SEARCH_ENGINES.map(engine => ({ value: engine.value, label: t(engine.label) }))} />;
  }
  if (item.config_key === 'file_parser.parse_method') return <Segmented value={value || 'auto'} options={PARSE_METHODS} onChange={onChange} />;
  const props = { value, placeholder: t('未配置'), 'aria-label': label, onChange: (event: { target: { value: string } }) => onChange(event.target.value) };
  return item.is_secret ? <Input.Password {...props} autoComplete="new-password" /> : <Input {...props} />;
}

/** 社区版的外部服务。密钥只回显掩码，没改过的掩码后端不会写回。 */
export function SystemServicePanel() {
  const [groups, setGroups] = useState<ServiceConfigGroup[]>([]);
  const [failed, setFailed] = useState(false);
  /** 改过但还没保存的值 */
  const [edited, setEdited] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState('');
  const [results, setResults] = useState<Record<string, { ok: boolean; text: string }>>({});

  const reload = useCallback(async () => {
    try {
      setGroups(await getMyServiceConfigs());
      setEdited({});
      setResults({});
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, []);
  useEffect(() => { void reload(); }, [reload]);

  const valueOf = (item: ServiceConfigItem) => edited[item.config_key] ?? item.config_value ?? '';
  const visible = (group: ServiceConfigGroup) => {
    if (group.group_key !== 'internet_search') return group.items;
    const engine = group.items.find(item => item.config_key === 'internet_search.engine');
    return group.items.filter(item => isInternetSearchConfigVisible(item.config_key, engine ? valueOf(engine) : 'tavily'));
  };
  const changes = groups.flatMap(visible).filter(item => item.config_key in edited).map(item => ({ key: item.config_key, value: edited[item.config_key] }));

  const save = async () => {
    setSaving(true);
    try {
      await updateMyServiceConfigs(changes);
      message.success(t('已保存，约 30 秒后生效'));
      await reload();
    } catch (error) {
      message.error((error as Error).message);
    } finally {
      setSaving(false);
    }
  };
  const test = async (key: string) => {
    setTesting(key);
    let result: { ok: boolean; text: string };
    try {
      const response = await testMyServiceConfig(key);
      result = response.success ? { ok: true, text: t('正常') } : { ok: false, text: response.error || t('连接失败') };
    } catch (error) {
      result = { ok: false, text: (error as Error).message };
    }
    setResults(previous => ({ ...previous, [key]: result }));
    setTesting('');
  };

  return <Page title={t('外部服务')} width="set" actions={<>
    <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => void reload()} />
    <Button type="primary" disabled={!changes.length} loading={saving} onClick={() => void save()}>{t('保存')}</Button>
  </>}>
    {failed && <Blank error inline title={t('服务配置加载失败')} onRetry={() => void reload()} />}
    {groups.map(group => {
      const items = visible(group);
      const fields = items.filter(item => !isBoolean(item));
      // 测试按钮跟在最能说明问题的那一项后面：密钥或地址
      const testAt = group.testable ? fields.find(item => item.is_secret || /url|endpoint|host/.test(item.config_key)) ?? fields[0] : undefined;
      const result = results[group.group_key];
      return <section key={group.group_key} className="jx-serviceGroup">
        <h2>{t(group.label)}</h2>
        {fields.map(item => <SetRow key={item.config_key} label={<span title={item.description ? t(item.description) : undefined}>{t(item.display_name)}</span>}>
          <div className="jx-setInline">
            <ValueField item={item} value={valueOf(item)} onChange={value => setEdited(previous => ({ ...previous, [item.config_key]: value }))} />
            {item === testAt && <Button size="small" loading={testing === group.group_key} onClick={() => void test(group.group_key)}>{t('测试')}</Button>}
            {item === testAt && result && <span className={result.ok ? 'jx-setNote' : 'jx-setError'} role="status">{result.text}</span>}
          </div>
        </SetRow>)}
        {items.filter(isBoolean).map(item => <label key={item.config_key} className="jx-setInline" title={item.description ? t(item.description) : undefined}>
          <Switch size="small" checked={valueOf(item).toLowerCase() === 'true'}
            onChange={value => setEdited(previous => ({ ...previous, [item.config_key]: String(value) }))} />{t(item.display_name)}</label>)}
      </section>;
    })}
  </Page>;
}

import type { ServiceConfigGroup } from '../../api';
import { t } from '../../i18n';
import { getInternetSearchEngineMeta } from '../../utils/internetSearchConfig';

export const PARSE_METHODS: Record<string, string> = { auto: t('自动'), ocr: 'OCR', txt: t('文本') };

export const valueIn = (group: ServiceConfigGroup | undefined, key: string) => group?.items.find(item => item.config_key === key)?.config_value ?? '';

/** 已经配好的搜索服务名称；没配好时为空 */
export function searchSummary(group?: ServiceConfigGroup): string {
  const engine = getInternetSearchEngineMeta(valueIn(group, 'internet_search.engine'));
  return valueIn(group, engine.apiKeyConfigKey) ? t(engine.label) : '';
}
export function parserSummary(group?: ServiceConfigGroup): string {
  return valueIn(group, 'file_parser.api_url') ? PARSE_METHODS[valueIn(group, 'file_parser.parse_method') || 'auto'] : '';
}

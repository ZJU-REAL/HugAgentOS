/**
 * 设置、首次运行引导、服务配置的共享常量。
 */
import type { InternetSearchEngineMeta } from '../utils/internetSearchConfig';
import { t } from '../i18n';
import type { ApiKeyExpiry } from '../components/common/apiKeyExpiry';

// ── 取值词表 ──

/** 联网搜索可选的引擎；apiKeyConfigKey 是后端系统配置的键，不能改。 消费方：admin/services/serviceFields、onboarding/ServiceStep、settings/SystemServicePanel、utils/internetSearchConfig。 */
export const INTERNET_SEARCH_ENGINES: InternetSearchEngineMeta[] = [
  {
    value: 'tavily',
    label: 'Tavily',
    apiKeyConfigKey: 'internet_search.tavily_api_key',
    apiKeyLabel: 'Tavily API Key',
  },
  {
    value: 'baidu',
    label: '百度千帆',
    apiKeyConfigKey: 'internet_search.baidu_api_key',
    apiKeyLabel: '百度搜索 API Key',
  },
  {
    value: 'langsearch',
    label: 'LangSearch',
    apiKeyConfigKey: 'internet_search.langsearch_api_key',
    apiKeyLabel: 'LangSearch API Key',
  },
  {
    value: 'deepseek',
    label: 'DeepSeek',
    apiKeyConfigKey: 'internet_search.deepseek_api_key',
    apiKeyLabel: 'DeepSeek Search API Key',
  },
];

/** 文档解析方式的显示名；取值是后端系统配置 file_parser 的选项。 消费方：onboarding/ServiceStep、onboarding/serviceSummary。 */
export const PARSE_METHODS: Record<string, string> = { auto: t('自动'), ocr: 'OCR', txt: t('文本') };

// ── 限制与超时 ──

/** 新建 API 密钥时默认的有效天数。 消费方：common/CreateApiKeyModal。 */
export const DEFAULT_API_KEY_EXPIRY: ApiKeyExpiry = 30;

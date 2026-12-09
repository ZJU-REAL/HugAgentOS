import { t } from '../../i18n';

/** 资料类型决定怎么分块。 */
export const CHUNK_METHOD_OPTIONS = [
  { value: 'structured', label: t('报告和制度') },
  { value: 'embedding_semantic', label: t('通用资料') },
  { value: 'recursive', label: t('长文档') },
  { value: 'laws', label: t('法律条款') },
  { value: 'qa', label: t('问答') },
];

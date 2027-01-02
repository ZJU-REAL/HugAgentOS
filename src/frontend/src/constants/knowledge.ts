/**
 * 知识库的共享常量（个人知识库与管理台知识库共用）。
 */
import { t } from '../i18n';

// ── 取值词表 ──

/** 资料类型决定怎么分块。 消费方：admin/knowledge/KbSettings、kb/IndexingConfigFields、kb/KbUpload。 */
export const CHUNK_METHOD_OPTIONS = [
  { value: 'structured', label: t('报告和制度') },
  { value: 'embedding_semantic', label: t('通用资料') },
  { value: 'recursive', label: t('长文档') },
  { value: 'laws', label: t('法律条款') },
  { value: 'qa', label: t('问答') },
];

/** 「知识」Tab 合并的页面类型；「摘要」自成一个 Tab，「索引」是虚拟总览视图 */
export const WIKI_KNOWLEDGE_TYPES = ['entity', 'concept', 'synthesis', 'comparison'] as const;

// ── 限制与超时 ──

/** 知识库文档列表每页条数。 消费方：kb/KbDocuments、kb/useKbDocuments。 */
export const KB_PAGE_SIZE = 20;

// ── 路径与文件名 ──

/** 知识库上传允许的扩展名（input accept）；后端校验见 core/workspace/files/content/file_validation.py。 消费方：admin/knowledge/KbUpload、kb/KbDocuments。 */
export const KB_UPLOAD_TYPES = '.pdf,.docx,.doc,.wps,.txt,.md,.csv,.json,.xlsx,.xls,.et,.dps,.png,.jpg,.jpeg,.webp,.gif';

import { t } from '../../i18n';
import type { PromptVersionDetail } from './promptTypes';

/** 后端合并同时保存的结果。conflicts 里 part_id 为 null 表示名称或说明。 */
export interface PromptMerge {
  merged: boolean;
  merged_with: string | null;
  conflicts: { part_id: string | null; field: string }[];
  conflict_copy: string | null;
  recreated: boolean;
}

interface SaveResult { version: PromptVersionDetail; merge: PromptMerge | null }

interface SaveDeps {
  /** 已绑定 token 和目标的请求函数，失败时抛错 */
  request: (path: string, init?: RequestInit) => Promise<{ data?: unknown } | undefined>;
  /** 版本详情地址，如 /v1/admin/prompts/versions/system/v5 */
  path: string;
}

const content = (version: PromptVersionDetail) => ({ name: version.name, description: version.description, parts: version.parts });

/**
 * 保存编辑中的内容，同时带上打开时读到的那份（base）和它的 revision。
 * 别人在此期间也存过时，后端按 base 做三方合并，返回合并后的版本；编辑器整份换成它。
 */
export async function saveVersion(saved: PromptVersionDetail, draft: PromptVersionDetail, { request, path }: SaveDeps): Promise<SaveResult> {
  const res = await request(path, { method: 'PUT', body: JSON.stringify({
    id: draft.id, kind: draft.kind, ...content(draft),
    ...(saved.revision != null ? { revision: saved.revision } : {}), base: content(saved),
  }) });
  const data = (res?.data && typeof res.data === 'object' ? res.data : {}) as Partial<PromptVersionDetail> & { merge?: PromptMerge };
  const { merge, ...rest } = data;
  // 旧后端只回少量字段，缺什么用本地的补上。
  const version = normalizeDetail({ ...draft, ...rest, parts: rest.parts ?? draft.parts, is_active: draft.is_active });
  return { version, merge: merge ?? null };
}

type SaveNotice = { level: 'success' | 'info' | 'warning'; text: string };

/** 保存后给用户的提示：普通保存、自动合并、有冲突、版本被删后重建。 */
export function mergeNotice(merge: PromptMerge | null, before: PromptVersionDetail, after: PromptVersionDetail): SaveNotice {
  if (!merge) return { level: 'success', text: t('已保存') };
  if (merge.recreated) return { level: 'warning', text: t('这个版本已被其他人删除，已按你的内容重新创建。') };
  const who = merge.merged_with || t('其他人');
  if (merge.conflicts.length) {
    const names = [...new Set(merge.conflicts.map(item => conflictName(item, before, after)))].join(t('、'));
    return { level: 'warning', text: merge.conflict_copy
      ? t('已与 {who} 的修改合并。{parts} 两人都改了，保留你的内容；对方的内容另存为版本“{copy}”。', { who, parts: names, copy: merge.conflict_copy })
      : t('已与 {who} 的修改合并。{parts} 两人都改了，保留你的内容。', { who, parts: names }) };
  }
  if (merge.merged) return { level: 'info', text: t('已与 {who} 的修改自动合并', { who }) };
  return { level: 'success', text: t('已保存') };
}

function conflictName({ part_id, field }: PromptMerge['conflicts'][number], before: PromptVersionDetail, after: PromptVersionDetail) {
  if (part_id === null) return field === 'name' ? t('名称') : field === 'description' ? t('说明') : field;
  const part = after.parts.find(item => item.part_id === part_id) ?? before.parts.find(item => item.part_id === part_id);
  return t('“{name}”', { name: part?.display_name || part_id });
}

/** 自建分类的片段可能没有存顺序和启停，读到后补齐。 */
export function normalizeDetail(detail: PromptVersionDetail): PromptVersionDetail {
  return { ...detail, parts: detail.parts.map((part, index) => ({ ...part, sort_order: part.sort_order ?? index * 10, is_enabled: part.is_enabled !== false })) };
}

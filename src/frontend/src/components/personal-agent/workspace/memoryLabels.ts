import { t } from '../../../i18n';
import type { MemoryPage, MemoryVersion } from '../api';

/** Page types in the order the index groups them; labels match personal_agent/memory/layout.py. */
export const PAGE_TYPES: { key: string; label: string }[] = [
  { key: 'person', label: '人' },
  { key: 'org', label: '组织' },
  { key: 'project', label: '项目' },
  { key: 'topic', label: '决定' },
  { key: 'procedure', label: '做法' },
];

export function typeLabel(type: string): string {
  const found = PAGE_TYPES.find((item) => item.key === type);
  return found ? t(found.label) : type;
}

/** Who wrote a change. The agent's own writing carries its name. */
const WRITERS: Record<string, string> = { analyzer: '每晚整理：分析', organizer: '每晚整理：整理', user: '你', system: '系统' };
export const WRITER_KEYS = ['online', ...Object.keys(WRITERS)];
export function writerLabel(writer: string, agentName: string): string {
  return writer === 'online' ? agentName : WRITERS[writer] ? t(WRITERS[writer]) : writer;
}

/** "Hugo 改了"：who did what in one change. */
export function changeText(item: MemoryVersion, agentName: string): string {
  const name = ['analyzer', 'organizer'].includes(item.writer) ? t('每晚整理') : writerLabel(item.writer, agentName);
  // Chinese text needs a space only after Latin letters.
  const who = /[\w)]$/.test(name) ? name + ' ' : name;
  const what = item.created ? t('{who}新建', { who }) : item.deleted ? t('{who}删除', { who }) : t('{who}修改', { who });
  return item.reverted_by ? what + t('，已撤销') : what;
}

/** A page's file name is its identifier; people call it by its first alias. */
export const pageTitle = (page: Pick<MemoryPage, 'name' | 'aliases'>) => page.aliases[0] || page.name;

/** memory/person-zhang-san.md → person-zhang-san; other files keep their workspace name. */
export function fileLabel(path: string, pages: MemoryPage[] = []): string {
  const known = pages.find(page => page.path === path);
  if (known) return pageTitle(known);
  const rel = path.replace(/^\/workspace\//, '');
  if (rel === 'memory/_index.md') return t('目录');
  const page = /^memory\/([a-z0-9-]+)\.md$/.exec(rel);
  if (page && !page[1].startsWith('_')) return page[1];
  return rel;
}

/**
 * 我的空间、项目、文件的共享常量。
 */
import type { SortKey } from '../stores/projectStore';

// ── 取值词表 ──

/** 收藏列表里，由自动化任务生成的会话 id 前缀（`automation:<task_id>`）；消费方：stores/mySpaceStore.ts。 */
export const AUTOMATION_FAVORITE_CHAT_PREFIX = 'automation:';

/** 收藏列表里，自动化任务条目的 id 前缀（`favorite-automation:<task_id>`）；消费方同上。 */
export const AUTOMATION_FAVORITE_ITEM_PREFIX = 'favorite-automation:';

/** 项目列表排序键到后端 sort 参数的映射；消费方：stores/projectStore.ts。 */
export const SORT_MAP: Record<SortKey, string> = {
  activity: '-last_activity_at',
  name: 'name',
  created: 'created',
};

// ── 限制与超时 ──

/** 我的空间列表每页条数（资源、收藏、文件夹内容）。后端对应 core/foundation/db/paging.py 的 DEFAULT_PAGE_SIZE；
 *  消费方：stores/mySpaceStore.ts。 */
export const LIST_PAGE_SIZE = 20;

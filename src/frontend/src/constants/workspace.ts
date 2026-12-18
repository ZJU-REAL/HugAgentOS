/**
 * 我的空间、项目、文件的共享常量。
 * FULL 的 stores 与 CE 覆盖层（ce/overlay/src/frontend/src/stores/）同名 store 共用这里的值，
 * 覆盖层不要再抄一份。
 */
import type { SortKey } from '../stores/projectStore';

// ── 取值词表 ──

/** GET /v1/artifacts 的 folder_id 哨兵值：只列根目录（user_folder_id IS NULL）。
 *  对应后端 core/db/repository/artifact.py 的同名常量；消费方：stores/mySpaceStore.ts（FULL 与 CE 覆盖层）。 */
export const ROOT_FOLDER_SENTINEL = '__root__';

/** 收藏列表里，由自动化任务生成的会话 id 前缀（`automation:<task_id>`）；消费方：stores/mySpaceStore.ts（FULL 与 CE 覆盖层）。 */
export const AUTOMATION_FAVORITE_CHAT_PREFIX = 'automation:';

/** 收藏列表里，自动化任务条目的 id 前缀（`favorite-automation:<task_id>`）；消费方同上。 */
export const AUTOMATION_FAVORITE_ITEM_PREFIX = 'favorite-automation:';

/** 项目列表排序键到后端 sort 参数的映射；消费方：stores/projectStore.ts（FULL 与 CE 覆盖层）。 */
export const SORT_MAP: Record<SortKey, string> = {
  activity: '-last_activity_at',
  name: 'name',
  created: 'created',
};

// ── 限制与超时 ──

/** 我的空间列表每页条数（资源、收藏、文件夹内容）。后端对应 core/db/paging.py 的 DEFAULT_PAGE_SIZE；
 *  消费方：stores/mySpaceStore.ts（FULL 与 CE 覆盖层）。 */
export const LIST_PAGE_SIZE = 20;

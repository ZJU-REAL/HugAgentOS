import { useState, type ReactNode } from 'react';
import type { MenuProps } from 'antd';
import { t } from '../../../i18n';

/** 已安装里搜不到时，接着列出市场里能装的。 */
export function searchGroups(installed: LibraryGroup[], market: LibraryGroup[], needle: string): LibraryGroup[] {
  if (!needle || installed.some(group => group.rows.length)) return installed;
  const rows = market.flatMap(group => group.rows).map(row => ({ ...row, id: `market:${row.id}` }));
  return rows.length ? [{ key: 'market', title: t('市场'), rows }] : [];
}

export interface LibraryRow {
  id: string;
  name: string;
  /** 单色线条图标；第三方产品用它自己的标志 */
  icon?: ReactNode;
  /** 名称后面的状态，只写需要注意的：审核中、已安装 */
  note?: ReactNode;
  /** 状态是失败原因，显示成红字 */
  error?: boolean;
  /** 悬停时出现的按钮，例如「安装」 */
  action?: ReactNode;
  /** 悬停时出现的 ⋯ 菜单 */
  menu?: MenuProps['items'];
}

export interface LibraryGroup {
  key: string;
  title?: string;
  rows: LibraryRow[];
  /** 默认收起，只显示标题和数量，例如「停用 2」 */
  folded?: boolean;
}

export interface LibrarySelection {
  id: string | null;
  /** 用户点开过某一项。窄屏据此决定显示清单还是详情；宽屏两边都显示 */
  open: boolean;
  select: (id: string) => void;
  close: () => void;
}

/** 没点过时选中第一项，并一直留在那一项（停用后它挪到别的分组也不跳走）；那一项不在清单里了才换。 */
export function useLibrarySelection(groups: LibraryGroup[]): LibrarySelection {
  const [picked, setPicked] = useState<string | null>(null);
  const [initial, setInitial] = useState<string | null>(null);
  const has = (id: string | null) => id !== null && groups.some(group => group.rows.some(row => row.id === id));
  const open = has(picked);
  const first = has(initial) ? initial : groups.find(group => !group.folded && group.rows.length)?.rows[0]?.id ?? null;
  if (first !== initial) setInitial(first);
  return { id: open ? picked : first, open, select: setPicked, close: () => setPicked(null) };
}

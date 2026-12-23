import assert from 'node:assert/strict';

import { matchesLocation } from '../src/components/sidebar/locationFilter';
import { compareSidebarItems, mergeGroupOrder, reorderGroupSequence } from '../src/utils/sidebarOrder';

{
  // 拖到目标之前 / 之后；拖到自己身上、跨组拖（id 不在本组）不产生新顺序。
  const cases: [string, string, 'before' | 'after', string[] | null][] = [
    ['c', 'a', 'before', ['c', 'a', 'b']],
    ['a', 'c', 'after', ['b', 'c', 'a']],
    ['a', 'c', 'before', ['b', 'a', 'c']],
    ['c', 'a', 'after', ['a', 'c', 'b']],
    ['a', 'a', 'before', null],
    ['x', 'a', 'before', null],
    ['a', 'x', 'after', null],
  ];
  for (const [dragged, target, edge, expected] of cases) {
    assert.deepEqual(reorderGroupSequence(['a', 'b', 'c'], dragged, target, edge), expected);
  }
}

// 并回全局顺序表：本组新序列整体接到尾部，别的组原样保留；超长时从头部（最久没动过的）截断。
assert.deepEqual(mergeGroupOrder(['p1', 'a', 'p2', 'b'], ['a', 'b'], ['b', 'a'], 500), ['p1', 'p2', 'b', 'a']);
assert.deepEqual(mergeGroupOrder(['x', 'y'], ['a'], ['a'], 2), ['y', 'a']);

{
  const sorted = (manual: string[], items: [string, number, boolean?][]) => {
    const order = new Map(manual.map((id, i) => [id, i] as const));
    return items.map(([id, updatedAt, pinned = false]) => ({ id, updatedAt, pinned }))
      .sort((x, y) => compareSidebarItems(x, y, order)).map((item) => item.id);
  };
  assert.deepEqual(sorted([], [['a', 1], ['b', 3], ['c', 2, true]]), ['c', 'b', 'a'], '默认：置顶优先，其余按更新时间倒序');
  const manual = ['a', 'b', 'c'];
  assert.deepEqual(sorted(manual, [['b', 999], ['c', 2], ['a', 1]]), ['a', 'b', 'c'], '手动顺序压过更新时间');
  assert.deepEqual(sorted(manual, [['b', 5], ['c', 4, true], ['a', 3]]), ['c', 'a', 'b'], '置顶仍然是外层键');
  assert.deepEqual(sorted(manual, [['a', 1], ['new1', 10], ['new2', 20], ['b', 2]]), ['new2', 'new1', 'a', 'b'], '新会话照常冒头');
}

// 位置筛选：[本机会话, 云端会话] 是否列出。
for (const [filter, expected] of [['all', [true, true]], ['local', [true, false]], ['cloud', [false, true]]] as const) {
  assert.deepEqual([true, false].map((isLocal) => matchesLocation(filter, isLocal)), expected, filter);
}
console.log('sidebar order tests passed');

import assert from 'node:assert/strict';

import { buildEntityStats, buildGraphData } from '../src/components/memory/memoryGraphModel';
import type { MemoryGraphRelation } from '../src/types';

const relations: MemoryGraphRelation[] = [
  { source: '张三', relationship: '就职于', target: '信息中心' },
  { source: '张三', relationship: '负责', target: '政务云迁移' },
  { source: '政务云迁移', relationship: '依赖', target: '信息中心' },
  { source: '李四', relationship: '协助', target: '政务云迁移' },
  // 同一对实体之间的第二条关系：各自成边，但不能让节点看起来多出一个邻居
  { source: '张三', relationship: '汇报给', target: '信息中心' },
];
const stats = buildEntityStats(relations);
assert.deepEqual(Object.fromEntries([...stats].map(([name, { role, neighbours }]) => [name, [role, neighbours]])), {
  张三: ['subject', 2], 信息中心: ['object', 2], 政务云迁移: ['hub', 3], 李四: ['subject', 1],
});

const graph = buildGraphData(stats, relations);
assert.equal(graph.nodes.length, 4);
assert.deepEqual(graph.edges.map((e) => e.label), relations.map((r) => r.relationship), '关系一条都不能丢');

// 只看某一类：留下和它有关的关系，每条边的两端都要在图上，否则力仿真会找不到端点。
const hub = buildGraphData(stats, relations, 'hub');
const names = new Set(hub.nodes.map((n) => n.slug));
assert.equal(hub.edges.length, 3);
for (const { source, target } of hub.edges) {
  assert.ok(source === '政务云迁移' || target === '政务云迁移');
  assert.ok(names.has(source) && names.has(target));
}
assert.deepEqual(buildGraphData(buildEntityStats([]), []).nodes, []);
console.log('memory graph tests passed');

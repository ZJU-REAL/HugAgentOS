import type { MemoryGraphRelation, WikiGraphData } from '../../types';

/**
 * 把关系三元组摊成一张图：实体去重成点，关系原样成边。
 * 单独成文件是为了能脱离浏览器直接验，见 scripts/test-memory-graph.ts。
 */

/** 实体在关系里担任的角色，由关系本身算出来：既发出又承接的是枢纽，只发出的是主体，只承接的是关联对象。 */
export type MemoryEntityRole = 'hub' | 'subject' | 'object';

interface MemoryEntityStat {
  name: string;
  role: MemoryEntityRole;
  /** 相异邻居数，决定点的大小；同两个实体之间有多条关系只算一个邻居。 */
  neighbours: number;
}

export function buildEntityStats(relations: MemoryGraphRelation[]): Map<string, MemoryEntityStat> {
  const outgoing = new Set(relations.map(r => r.source));
  const incoming = new Set(relations.map(r => r.target));
  const neighbours = new Map<string, Set<string>>();
  const link = (a: string, b: string) => neighbours.set(a, (neighbours.get(a) || new Set()).add(b));
  for (const r of relations) { link(r.source, r.target); link(r.target, r.source); }
  return new Map([...neighbours].map(([name, linked]) => [name, {
    name,
    role: outgoing.has(name) && incoming.has(name) ? 'hub' : outgoing.has(name) ? 'subject' : 'object',
    neighbours: linked.size,
  }]));
}

/** 成图。给了角色就只留下和这类实体有关的关系，两端都画出来。 */
export function buildGraphData(stats: Map<string, MemoryEntityStat>, relations: MemoryGraphRelation[], role?: MemoryEntityRole): WikiGraphData {
  const kept = role ? relations.filter(r => stats.get(r.source)?.role === role || stats.get(r.target)?.role === role) : relations;
  const names = new Set(kept.flatMap(r => [r.source, r.target]));
  return {
    nodes: [...names].map(name => ({ slug: name, title: name, page_type: stats.get(name)?.role || 'object', link_count: stats.get(name)?.neighbours || 0 })),
    edges: kept.map(r => ({ source: r.source, target: r.target, label: r.relationship })),
  };
}

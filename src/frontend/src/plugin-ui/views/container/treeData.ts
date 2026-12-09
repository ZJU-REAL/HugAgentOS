import { readArray, readNumber, readRecord, readText } from '../../pointer';

export interface TreeNode {
  id: string;
  label: string;
  nodeId: string;
  /** Declared record count; a branch without one adds up its children. */
  count?: number;
  raw: Record<string, unknown>;
  children: TreeNode[];
}

/** Walk the payload into a tree using the manifest's pointers. */
export function buildTree(data: unknown, map: Record<string, unknown>, maxLevels: number): TreeNode | null {
  const visit = (record: Record<string, unknown>, level: number, path: string): TreeNode | null => {
    const label = readText(record, map.label);
    if (!label) return null;
    const children = (level < maxLevels ? readArray(record, map.children) : [])
      .filter((child): child is Record<string, unknown> => child !== null && typeof child === 'object' && !Array.isArray(child))
      .map((child, index) => visit(child, level + 1, `${path}.${index}`))
      .filter((child): child is TreeNode => child !== null);
    const declared = readNumber(record, map.badge);
    const total = children.reduce((sum, child) => sum + (child.count ?? 0), 0);
    return { id: path, label, nodeId: readText(record, map.node_id), count: declared ?? (total || undefined), raw: record, children };
  };
  const root = readRecord(data, map.root);
  return Object.keys(root).length ? visit(root, 1, 'root') : null;
}

/** The branch with only the nodes (and their ancestors) whose name contains the keyword. */
export function filterTree(node: TreeNode, keyword: string): TreeNode | null {
  if (node.label.toLowerCase().includes(keyword)) return node;
  const children = node.children.map(child => filterTree(child, keyword)).filter((child): child is TreeNode => child !== null);
  return children.length ? { ...node, children } : null;
}

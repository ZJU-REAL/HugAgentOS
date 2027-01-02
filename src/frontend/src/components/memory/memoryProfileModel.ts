export interface ProfileEntry { key: string | null; text: string }

/** 档案的一行：`- **字段**: 内容`。和后端 core/memory/profile/service.py 的解析一致；其余行原样保留，不能单条修改。 */
const FIELD = /^\s*-?\s*\*\*([^*]+?)\*\*\s*[:：]\s*(.+?)\s*$/;

export function profileEntries(markdown: string): ProfileEntry[] {
  return markdown.split('\n').filter(line => line.trim()).map(line => {
    const field = FIELD.exec(line);
    return field ? { key: field[1].trim(), text: field[2] } : { key: null, text: line.replace(/^\s*(?:#+|[-*])\s+/, '') };
  });
}

/**
 * Older session histories persisted MCP tools as `mcp__<server>__<tool>`; display and mapping match on
 * the bare name, so messages are normalized through this function on ingest.
 */
export function stripMcpToolPrefix(name: string): string {
  const m = /^mcp__(.+?)__(.+)$/.exec(name);
  return m ? m[2] : name;
}

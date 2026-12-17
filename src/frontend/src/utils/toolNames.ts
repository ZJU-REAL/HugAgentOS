/**
 * AgentScope 2.0 used to name MCP tools as `mcp__<server>__<tool>` (the backend now restores the bare
 * name at the source, but older session histories persisted the prefixed tool_name / tool_display_name).
 * Display and mapping (TOOL_NAME_OVERRIDES / toolDisplayNames / TOOL_ICONS)
 * always match on the server-side bare name, so messages are normalized through this function on ingest.
 */
export function stripMcpToolPrefix(name: string): string {
  const m = /^mcp__(.+?)__(.+)$/.exec(name);
  return m ? m[2] : name;
}

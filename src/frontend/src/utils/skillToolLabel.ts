/**
 * Name shown after "激活技能：" on a load_skill row.
 *
 * The model can load a skill with an explicit tool call (input carries
 * `skill_name` / `name`) or by reading its SKILL.md with a file tool, in which
 * case the input only has a path. The backend replaces either result with the
 * skill card (`kind: "skill_detail"`), so the card's name fills the gap.
 */
export function skillRowName(input: unknown, output: unknown): string {
  const args = input && typeof input === 'object' ? (input as Record<string, unknown>) : {};
  const fromInput = args.skill_name || args.name;
  if (typeof fromInput === 'string' && fromInput) return fromInput;
  return skillCardName(output);
}

/** The skill card's display name, falling back to its id ('' when neither is set). */
export function skillCardName(card: unknown): string {
  const data = card && typeof card === 'object' ? (card as Record<string, unknown>) : {};
  for (const value of [data.name, data.skill_id]) {
    if (typeof value === 'string' && value) return value;
  }
  return '';
}

import type { ReactElement } from 'react';

/** Learning skills from conversations is not part of the Community Edition. */
export const SkillDistillList = undefined as ((props: { selectedId?: string; onSelect: (id: string) => void }) => ReactElement) | undefined;

export function SkillDistillPanel(_props: { selectedId?: string; onSelect: (id?: string) => void; onBack: () => void }): null {
  return null;
}

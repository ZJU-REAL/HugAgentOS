import type { ReactNode } from 'react';

/** One line of the agent's settings: the name on the left, what it is set to on the right. */
export function SettingField({ label, children }: { label: string; children: ReactNode }) {
  return <div className="pa-set" role="group" aria-label={label}><span>{label}</span><div>{children}</div></div>;
}

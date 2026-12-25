import { t } from '../../i18n';
import type { ChatMessage } from '../../types';

/** Forked cards describe past decisions; they must not poll or mutate source jobs. */
export function MessageInheritedCards({ m }: { m: ChatMessage }) {
  const entries = m.evolution?.state === 'settled' ? m.evolution.entries ?? [] : [];
  return <>
    {entries.length > 0 && <details className="jx-foldLine">
      <summary>{t('历史记忆（只读）')}</summary>
      <ul>{entries.map((entry, index) => <li key={index} title={[entry.applies_to, entry.why].filter(Boolean).join('，') || undefined}>{entry.text}</li>)}</ul>
    </details>}
  </>;
}

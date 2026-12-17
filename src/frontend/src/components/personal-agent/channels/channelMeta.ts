import type { CHANNELS } from '../../../constants/channels';
import { t } from '../../../i18n';

/** A platform's name inside a Chinese sentence: Latin names are set off by a space. */
export function channelInText(meta: (typeof CHANNELS)[number]): string {
  const label = t(meta.label);
  return /^[A-Za-z]/.test(label) ? ' ' + label : label;
}

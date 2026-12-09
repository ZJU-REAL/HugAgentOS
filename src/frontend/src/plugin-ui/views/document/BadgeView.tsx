/** One-line completion badge — the lightest possible tool result. */

import { CircleCheck } from 'lucide-react';

import { t } from '../../../i18n';
import { readText } from '../../pointer';
import type { ViewProps } from '../../ViewProps';

export function BadgeView({ data, map }: ViewProps) {
  const text = readText(data, map.text) || t('工具执行完成');
  return (
    <div className="jx-pv-badge">
      <CircleCheck className="jx-pv-badgeIcon" />
      <span>{text}</span>
    </div>
  );
}

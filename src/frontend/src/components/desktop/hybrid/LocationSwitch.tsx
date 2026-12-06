import type { ReactNode } from 'react';
import { Segmented } from 'antd';
import { Laptop } from 'lucide-react';
import { t } from '../../../i18n';
import './hybrid.css';

export type RunLocation = 'cloud' | 'local';

/** 双模式里「在哪运行」的统一开关：云端 | 本机（desk-57 / 58 / 59）。 */
export function LocationSwitch({ value, onChange, localDisabled, label, disabled }: {
  value: RunLocation; onChange: (value: RunLocation) => void; localDisabled?: boolean; label: string; disabled?: boolean;
}) {
  return <Segmented aria-label={label} value={value} disabled={disabled}
    onChange={(next) => onChange(next as RunLocation)}
    options={[{ value: 'cloud', label: t('云端') }, { value: 'local', label: t('本机'), disabled: localDisabled }]} />;
}

/** 「本机 · 名称」的灰底小标记。 */
export function LocalTag({ name }: { name?: string }) {
  return <span className="jx-localTag"><Laptop />{name ? t('本机 · {name}', { name }) : t('本机')}</span>;
}

/** 开关下面的一行灰字补充。 */
export function LocationNote({ children }: { children: ReactNode }) {
  return <div className="jx-locNote">{children}</div>;
}

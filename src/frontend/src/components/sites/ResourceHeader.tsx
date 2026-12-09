import type { ReactNode } from 'react';
import { ArrowLeft } from 'lucide-react';
import { t } from '../../i18n';
import { IconButton } from '../ui';

export interface ResourceTab { key: string; label: string; children: ReactNode }

/** Title, one line of facts, actions and the tabs of the selected site or service. */
export function ResourceHeader({ title, detail, actions, tabs, tab, onTab, onBack, children }: {
  title: string; detail: string; actions: ReactNode; tabs: ResourceTab[]; tab: string; onTab: (key: string) => void;
  onBack?: () => void; children?: ReactNode;
}) {
  return <article className="jx-sites-detail">
    <header className="jx-sites-head">
      {onBack && <IconButton label={t('返回站点列表')} icon={<ArrowLeft />} onClick={onBack} />}
      <h2>{title}</h2><span>{detail}</span>
      {/* layout-ok: the header row wraps as a whole */}
      <div>{actions}</div>
    </header>
    <nav className="jx-sites-tabs" role="tablist" aria-label={title}>
      {tabs.map(({ key, label }) => <button key={key} type="button" role="tab" className="jx-sites-tab" aria-selected={key === tab} onClick={() => onTab(key)}>{label}</button>)}
    </nav>
    {children}
    {tabs.find(item => item.key === tab)?.children}
  </article>;
}

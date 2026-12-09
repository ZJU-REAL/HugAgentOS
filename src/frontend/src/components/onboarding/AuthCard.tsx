import type { ReactNode } from 'react';
import { usePageConfig } from '../../hooks/usePageConfig';
import { usePageConfigStore } from '../../stores/pageConfigStore';
import { resolveLoginLogoUrl } from '../../utils/pageConfigDefaults';

/** 登录前后的整页卡片，和登录页同一个样子。 */
export function AuthCard({ title, children }: { title: string; children: ReactNode }) {
  const brandName = usePageConfig('branding.product_name', 'HugAgentOS');
  const logo = usePageConfigStore(s => resolveLoginLogoUrl(s.config.branding));
  return <main className="jx-authPage"><section className="jx-authCard">
    <header><img src={logo} alt={brandName} /><h1>{title}</h1></header>
    {children}
  </section></main>;
}

import { useEffect, useRef } from 'react';
import { Button } from 'antd';
import { ArrowLeft, ExternalLink, RefreshCw } from 'lucide-react';
import { ApiDocPanel } from './components/apidoc/ApiDocPanel';
import { IconButton } from './components/ui';
import { useAdminPlatformFavicon } from './hooks/useDocumentFavicon';
import { usePageConfig, usePageConfigPolling } from './hooks/usePageConfig';
import { t } from './i18n';

export default function ApiDocApp() {
  usePageConfigPolling();
  const platformName = usePageConfig('navigation.admin_platform.product_name', 'HugAgentOS');
  const label = usePageConfig('navigation.admin_platform.apidoc_label', t('接口文档'));
  const logo = usePageConfig('branding.logo_url', '/home/logo.svg');
  useEffect(() => { document.title = `${platformName} — ${label}`; }, [platformName, label]);
  useAdminPlatformFavicon();
  const reload = useRef<(() => void) | null>(null);
  return <div className="jx-apiDoc">
    <header>
      <IconButton label={t('返回后台')} icon={<ArrowLeft />} onClick={() => { window.location.href = '/config'; }} />
      <img src={logo} alt="" /><strong>{label}</strong>
      <Button type="text" size="small" icon={<ExternalLink />} onClick={() => window.open('/docs', '_blank')}>Swagger</Button>
      <Button type="text" size="small" icon={<ExternalLink />} onClick={() => window.open('/redoc', '_blank')}>ReDoc</Button>
      <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => reload.current?.()} />
    </header>
    <ApiDocPanel onReloadRef={reload} />
  </div>;
}

import { useEffect, type ReactNode } from 'react';
import { t } from '../i18n';
import { useSidebarLayoutStore } from '../stores/sidebarLayoutStore';
import { AppLoadingSkeleton } from './common';
import { LoadError } from './common/LoadState';

export function SidebarLayoutGate({ userId, children }: { userId: string; children: ReactNode }) {
  const { userId: loadedUser, status, load, reset } = useSidebarLayoutStore();
  useEffect(() => {
    void load(userId);
    return reset;
  }, [userId, load, reset]);
  if (loadedUser !== userId || status === 'idle' || status === 'loading') return <AppLoadingSkeleton />;
  if (status === 'error') return <LoadError title={t('页面加载失败')} onRetry={() => void load(userId)} />;
  return children;
}

import { lazy, Suspense, type ReactNode } from 'react';
import { useDelayedFlag } from '../hooks/useDelayedFlag';
import { t } from '../i18n';
import { useAuthStore } from '../stores/authStore';
import { AppLoadingSkeleton, AuthExpiredModal } from './common';
import { AuthCard } from './onboarding/AuthCard';

// The forced password change is a one-off screen: it stays out of the boot bundle.
const PasswordManagementPanel = lazy(() => import('./settings/PasswordManagementPanel').then(m => ({ default: m.PasswordManagementPanel })));

/** A signed-in account with a usable password; shared by the workspace and chat links. */
export function AccountGate({ children }: { children: ReactNode }) {
  const { authUser, authChecking, authExpiredUrl } = useAuthStore();
  const showAuthSkeleton = useDelayedFlag(authChecking);

  if (authChecking) {
    return showAuthSkeleton ? <AppLoadingSkeleton /> : null;
  }

  if (!authUser || window.location.pathname.startsWith('/mock-sso/login')) {
    return authExpiredUrl ? <AuthExpiredModal /> : null;
  }

  if (authUser.must_change_password) {
    return <AuthCard title={t('先换掉默认密码')}><Suspense fallback={null}><PasswordManagementPanel forced /></Suspense></AuthCard>;
  }
  return children;
}

import { SidebarLayoutGate } from './SidebarLayoutGate';
import { lazy, Suspense, type ReactNode } from 'react';
import { useAuthStore } from '../stores/authStore';
import { useDeploymentModeStore } from '../stores/deploymentModeStore';
import { CapabilitySyncGate } from './desktop/CapabilitySyncGate';
import { CloudReconnectNotice } from './desktop/CloudReconnectNotice';
import { AccountGate } from './AccountGate';
import { AppLoadingSkeleton } from './common';

// The first-run setup stays out of the boot bundle.
const FirstRunSetup = lazy(() => import('./onboarding/FirstRunSetup').then(m => ({ default: m.FirstRunSetup })));
export function AppAuthGate({ children }: { children: ReactNode }) {
  return <AccountGate><WorkspaceGate>{children}</WorkspaceGate></AccountGate>;
}

function WorkspaceGate({ children }: { children: ReactNode }) {
  const authUser = useAuthStore(s => s.authUser)!;
  const setAuthUser = useAuthStore(s => s.setAuthUser);
  const { isDesktop: isDesktopShell, provisionMode: desktopProvisionMode, capabilityGateOpen, loaded: deploymentModeLoaded } = useDeploymentModeStore();

  // CE 首次配置向导（模型/搜索引擎等）只面向云端部署/Web 侧与桌面纯本机形态。
  // 桌面双模式跳过：配置以云端为准并经身份桥下发本机，客户端无需再引导一遍。
  if (authUser.onboarding_required) {
    if (!deploymentModeLoaded) {
      return null; // 部署形态探测完成前不闪现向导（web 上探测瞬时完成）
    }
    if (!(isDesktopShell && desktopProvisionMode === 'dual')) {
      return (
        <Suspense fallback={<AppLoadingSkeleton />}>
          <FirstRunSetup
            user={authUser}
            onComplete={() => setAuthUser({ ...authUser, onboarding_required: false })}
          />
        </Suspense>
      );
    }
  }

  // 同步页只挡「本次登录还没同步好」的那一段：一旦放行就不再因为后台续期或断网
  // 把用户踢回来（壳会保留已就绪的能力并在后台重试），只有身份丢失才重新打开。
  if (desktopProvisionMode === 'dual' && capabilityGateOpen) {
    return <CapabilitySyncGate />;
  }

  return (
    <>
      <SidebarLayoutGate userId={authUser.user_id}>{children}</SidebarLayoutGate>
      {desktopProvisionMode === 'dual' && <CloudReconnectNotice />}
    </>
  );
}

import { useState } from 'react';
import { LoaderCircle } from 'lucide-react';
import type { RequestTarget } from '../../api';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { DingTalkConnect } from '../settings/DingTalkConnect';
import { EmailConnect } from '../settings/EmailConnect';
import { LarkConnect } from '../settings/LarkConnect';
import { YidaConnect } from '../settings/YidaConnect';
import { LarkAppInitCard } from './LarkAppInitCard';
import { LocationNote, LocationSwitch } from '../desktop/hybrid/LocationSwitch';

const PANELS = { dingtalk: DingTalkConnect, lark: LarkConnect, email: EmailConnect, yida: YidaConnect };

/** 插件要用的账号。桌面双模式下本机和云端各连各的。 */
export function PluginAccountConnection({ connection }: { connection: string }) {
  const { isDesktop, provisionMode, localReady } = useDeploymentModeStore();
  const dual = isDesktop && provisionMode === 'dual';
  const [selected, setSelected] = useState<RequestTarget>('local');
  const target: RequestTarget = dual ? selected : isDesktop && provisionMode === 'local_only' ? 'local' : 'cloud';
  const Panel = PANELS[connection as keyof typeof PANELS];
  if (!Panel) return null;
  return <>
    {dual && <div><LocationSwitch label={t('账号连接位置')} value={target} onChange={setSelected} /></div>}
    {dual && target === 'local' && !localReady ? <LocationNote><LoaderCircle className="jx-spin" />{t('本机服务正在启动，请稍候')}</LocationNote> : <div key={target}>
      {connection === 'lark' && <LarkAppInitCard target={target} />}
      <Panel target={target} />
    </div>}
  </>;
}

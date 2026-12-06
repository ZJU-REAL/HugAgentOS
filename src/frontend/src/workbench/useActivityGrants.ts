import { useEffect, useMemo, useState } from 'react';
import { t } from '../i18n';
import { registerActivity, scopedActivityRequest, type ActivityContext } from './activityApi';
import { reloadActivity } from './activityStore';

/** Keeps the instance registered while it is retained, and stores what the user lets it do. */
export function useActivityGrants(context: ActivityContext, enabled: boolean) {
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [granted, setGranted] = useState<string[]>([]);
  const key = JSON.stringify(context);
  const stable = useMemo(() => JSON.parse(key) as ActivityContext, [key]);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const live = (apply: () => void) => { if (!controller.signal.aborted) apply(); };
    const expired = () => live(() => { setReady(false); setError(t('应用活动授权已失效')); });
    setReady(false); setGranted([]); setError('');
    const renew = () => registerActivity(stable, controller.signal).then(() => live(() => setReady(true))).catch(expired);
    registerActivity(stable, controller.signal)
      .then(() => scopedActivityRequest<{ capabilities: string[] }>(stable, '/consent', 'GET', undefined, controller.signal))
      .then(value => live(() => { setGranted(value.capabilities); setReady(true); }))
      .catch(expired);
    const timer = setInterval(() => void renew(), 30000);
    return () => {
      clearInterval(timer); controller.abort();
      void scopedActivityRequest(stable, '', 'DELETE').catch(() => undefined);
    };
  }, [stable, enabled]);
  const run = async (work: () => Promise<unknown>, failure: string) => {
    setBusy(true); setError('');
    try { await work(); reloadActivity(); return true; }
    catch { setError(failure); return false; }
    finally { setBusy(false); }
  };
  return {
    granted, error, disabled: !ready || busy,
    grant: async (capability: string, on: boolean) => {
      const capabilities = on ? [...granted, capability] : granted.filter(value => value !== capability);
      if (await run(() => scopedActivityRequest(context, '/consent', 'POST', { capabilities }), t('应用活动授权失败，请重试'))) setGranted(capabilities);
    },
    startBackground: (resourceId: string) => run(() => scopedActivityRequest(context, '/background', 'POST', { resourceId }), t('后台运行的应用已达上限，请先停止一个')),
  };
}

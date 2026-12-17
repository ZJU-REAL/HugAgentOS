import { useCallback, useEffect, useRef, useState } from 'react';
import { message } from 'antd';
import { cancelMcpMarketOAuth } from '../../api';
import {
  getPluginMcpAuthorization, revokePluginMcpOAuth, startPluginMcpOAuth, type PluginMcpAuthorization,
} from '../../api/plugins';
import { t } from '../../i18n';
import { runMcpOAuthPopup, type McpOAuthAttempt } from './mcpOAuthPopup';
import { OAUTH_CANCELLED } from '../../constants/catalog';

export interface OAuthAppValues {
  client_id?: string;
  client_secret?: string;
  scopes?: string[];
}

/**
 * Sign-in state of one plugin's connectors. Held by the page rather than the panel,
 * so moving between the plugin and its connector neither re-checks a slow service
 * nor cancels a sign-in under way.
 */
export function usePluginMcpAuthorization(installId: string | null, onChanged: () => Promise<void>) {
  const [items, setItems] = useState<PluginMcpAuthorization[]>([]);
  const [checking, setChecking] = useState(false);
  /** The sign-in under way; `url` is empty until the authorization server answers. */
  const [flow, setFlow] = useState<{ serverId: string; url: string } | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const attemptRef = useRef<McpOAuthAttempt | null>(null);

  const cancel = useCallback(() => {
    const attempt = attemptRef.current;
    attemptRef.current = null;
    setFlow(null);
    if (!attempt) return;
    attempt.cancelled = true;
    attempt.popup?.close();
    if (attempt.flowId) void cancelMcpMarketOAuth(attempt.flowId).catch(() => undefined);
  }, []);

  const load = useCallback(async (signal?: AbortSignal) => {
    if (!installId) return;
    setChecking(true);
    try {
      const next = await getPluginMcpAuthorization(installId, signal);
      if (!signal?.aborted) setItems(next);
    } catch {
      // Unknown status (e.g. a plugin synced from another device) simply shows no panel.
    } finally {
      if (!signal?.aborted) setChecking(false);
    }
  }, [installId]);

  useEffect(() => {
    const controller = new AbortController();
    setItems([]);
    setErrors({});
    setChecking(false);
    void load(controller.signal);
    return () => { controller.abort(); cancel(); };
  }, [cancel, load]);

  const setAuthorized = (serverId: string, authorized: boolean) =>
    setItems((prev) => prev.map((item) => (item.server_id === serverId ? { ...item, authorized, reachable: true } : item)));

  const connect = async (item: PluginMcpAuthorization, readApp?: () => Promise<OAuthAppValues>, onStarted?: () => void) => {
    if (!installId) return;
    // Open the consent tab inside the click, before any await, or browsers block it.
    const popup = window.open('about:blank', '_blank');
    let app: OAuthAppValues = {};
    try {
      if (readApp) app = await readApp();
    } catch {
      popup?.close();
      return;
    }
    onStarted?.();
    cancel();
    const attempt: McpOAuthAttempt = { flowId: '', popup, cancelled: false };
    attemptRef.current = attempt;
    const serverId = item.server_id;
    setErrors((prev) => ({ ...prev, [serverId]: '' }));
    setFlow({ serverId, url: '' });
    try {
      const started = await startPluginMcpOAuth(installId, serverId, app);
      await runMcpOAuthPopup(attempt, started, () => undefined, (url) => {
        if (attemptRef.current === attempt) setFlow({ serverId, url });
      });
      setAuthorized(serverId, true);
      message.success(t('「{name}」账号已连接', { name: item.name }));
      await onChanged();
    } catch (error) {
      popup?.close();
      const reason = (error as Error).message;
      if (!attempt.cancelled && reason !== OAUTH_CANCELLED) setErrors((prev) => ({ ...prev, [serverId]: reason }));
    } finally {
      if (attemptRef.current === attempt) {
        attemptRef.current = null;
        setFlow(null);
      }
    }
  };

  const disconnect = async (item: PluginMcpAuthorization) => {
    if (!installId) return;
    try {
      await revokePluginMcpOAuth(installId, item.server_id);
      setAuthorized(item.server_id, false);
    } catch (error) {
      message.error((error as Error).message || t('断开失败'));
    }
  };

  return { items, checking, flow, errors, connect, disconnect, cancel, refresh: () => void load() };
}

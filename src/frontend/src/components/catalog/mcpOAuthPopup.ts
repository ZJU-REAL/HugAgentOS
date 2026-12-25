import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import { message } from 'antd';
import { t } from '../../i18n';
import { cancelMcpMarketOAuth, getMcpMarketOAuthStatus } from '../../api';
import { OAUTH_CANCELLED } from '../../constants/catalog';

export interface McpOAuthAttempt { flowId: string; popup: Window | null; cancelled: boolean; }

export async function runMcpOAuthPopup(
  attempt: McpOAuthAttempt,
  started: { flow_id: string; authorization_url: string },
  onStage: (stage: string) => void,
  onAuthorizationUrl?: (url: string) => void,
): Promise<{ server_id?: string; action?: string }> {
  const { popup } = attempt;
  if (!popup) throw new Error(t('浏览器阻止了 OAuth 登录窗口，请允许弹窗后重试'));
  attempt.flowId = started.flow_id;
  if (attempt.cancelled) { await cancelMcpMarketOAuth(started.flow_id); throw new Error(OAUTH_CANCELLED); }
  popup.opener = null;
  let authorizationUrl = started.authorization_url || '';
  if (authorizationUrl) { popup.location.href = authorizationUrl; onAuthorizationUrl?.(authorizationUrl); }
  else message.info(t('正在与服务方建立安全连接，请稍候…'));
  let status = await getMcpMarketOAuthStatus(started.flow_id);
  for (let tick = 0; tick < 300 && !['completed', 'failed'].includes(status.status); tick += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    if (attempt.cancelled) throw new Error(OAUTH_CANCELLED);
    status = await getMcpMarketOAuthStatus(started.flow_id);
    onStage(status.status);
    if (!authorizationUrl && status.authorization_url) {
      authorizationUrl = status.authorization_url;
      popup.location.href = authorizationUrl;
      onAuthorizationUrl?.(authorizationUrl);
    }
  }
  popup.close();
  if (status.status !== 'completed') throw new Error(status.error || t('OAuth 登录超时或失败'));
  return status.result || {};
}

export function abortMcpOAuth(attemptRef: RefObject<McpOAuthAttempt | null>) {
  const attempt = attemptRef.current;
  attemptRef.current = null;
  if (!attempt) return;
  attempt.cancelled = true;
  attempt.popup?.close();
  if (attempt.flowId) void cancelMcpMarketOAuth(attempt.flowId).catch(() => undefined);
}

export function useMcpOAuthFlow() {
  const [busy, setBusy] = useState(false);
  const [stage, setStage] = useState('');
  const [loginUrl, setLoginUrl] = useState('');
  const attemptRef = useRef<McpOAuthAttempt | null>(null);

  const abort = useCallback(() => abortMcpOAuth(attemptRef), []);
  useEffect(() => abort, [abort]);

  const execute = useCallback(async <T,>(
    isOAuth: boolean,
    validate: () => Promise<T>,
    run: (values: T, runOAuth: (started: { flow_id: string; authorization_url: string }) => Promise<{ server_id?: string; action?: string }>) => Promise<void>,
    onError: (msg: string) => void,
  ) => {
    const popup = isOAuth ? window.open('about:blank', '_blank') : null;
    let values: T;
    try { values = await validate(); } catch { popup?.close(); return; }
    const attempt: McpOAuthAttempt | null = isOAuth ? { flowId: '', popup, cancelled: false } : null;
    attemptRef.current = attempt;
    setBusy(true); setLoginUrl(''); setStage(attempt ? 'starting' : '');
    try {
      await run(values, (started) => runMcpOAuthPopup(attempt!, started, setStage, setLoginUrl));
    } catch (err) {
      popup?.close();
      const text = (err as Error).message;
      if (!attempt?.cancelled && text !== OAUTH_CANCELLED) onError(text);
    } finally {
      if (attemptRef.current === attempt) attemptRef.current = null;
      setStage(''); setBusy(false);
    }
  }, []);

  return { busy, setBusy, stage, loginUrl, abort, execute };
}

import { useCallback, useEffect, useRef, useState } from 'react';
import { message } from 'antd';
import { usePolling } from '../../hooks/usePolling';

interface DeviceFlowStatusBase { status: string; }
export interface DeviceFlowApi<S extends DeviceFlowStatusBase, P = void> {
  getStatus: (probe: boolean) => Promise<S>;
  start: () => Promise<S>;
  poll: (arg: P | undefined) => Promise<S>;
  disconnect: () => Promise<S>;
}

const LIVENESS_INTERVAL = 60_000;

export function useDeviceFlowConnection<S extends DeviceFlowStatusBase, P = void>({
  api, messages, pollInterval = 3000, mergePolled, onStarted,
}: {
  api: DeviceFlowApi<S, P>;
  messages: { loadFailed: string; startFailed: string; connected: string; disconnected: string; disconnectFailed: string };
  pollInterval?: number;
  mergePolled?: (prev: S | null, next: S) => S;
  onStarted?: (status: S) => void;
}) {
  const [status, setStatus] = useState<S | null>(null);
  const [loading, setLoading] = useState(true);
  const [connecting, setConnecting] = useState(false);
  const generation = useRef(0);
  const pollArg = useRef<P | undefined>(undefined);
  const apiRef = useRef(api);
  const optionsRef = useRef({ messages, mergePolled, onStarted });
  useEffect(() => { apiRef.current = api; optionsRef.current = { messages, mergePolled, onStarted }; });

  const refresh = useCallback(async (probe = false, silent = false) => {
    if (!silent) setLoading(true);
    const gen = generation.current;
    try {
      const next = await apiRef.current.getStatus(probe);
      if (gen === generation.current) setStatus(next);
    }
    catch { if (!silent) message.error(optionsRef.current.messages.loadFailed); }
    finally { if (!silent) setLoading(false); }
  }, []);

  useEffect(() => { void refresh(true); }, [refresh]);
  const current = status?.status;
  usePolling(() => refresh(true, true), { interval: LIVENESS_INTERVAL, enabled: current === 'connected' });

  const pollOnce = useCallback(async () => {
    const gen = generation.current;
    let next: S;
    try { next = await apiRef.current.poll(pollArg.current); } catch { return; }
    if (gen !== generation.current) return;
    const { mergePolled: merge, messages: texts } = optionsRef.current;
    setStatus((prev) => (merge ? merge(prev, next) : next));
    if (next.status === 'connected') message.success(texts.connected);
  }, []);
  usePolling(pollOnce, { interval: pollInterval, enabled: current === 'pending' });

  const connect = useCallback(async () => {
    generation.current += 1; pollArg.current = undefined; setConnecting(true);
    try { const next = await apiRef.current.start(); setStatus(next); optionsRef.current.onStarted?.(next); }
    catch { message.error(optionsRef.current.messages.startFailed); }
    finally { setConnecting(false); }
  }, []);

  const continueWith = useCallback((arg: P) => {
    pollArg.current = arg;
    setStatus((prev) => (prev ? { ...prev, status: 'pending' } : prev));
  }, []);

  const disconnect = useCallback(async () => {
    generation.current += 1;
    try {
      const next = await apiRef.current.disconnect();
      setStatus(next);
      if (next.status === 'disconnected') message.success(optionsRef.current.messages.disconnected);
    }
    catch { message.error(optionsRef.current.messages.disconnectFailed); }
  }, []);

  const cancel = useCallback(async () => {
    generation.current += 1;
    try { setStatus(await apiRef.current.disconnect()); } catch { await refresh(); }
  }, [refresh]);

  return { status, loading, connecting, refresh, connect, continueWith, disconnect, cancel };
}

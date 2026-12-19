import { useEffect, useState } from 'react';
import { Button, Switch, message, type MenuProps, Checkbox, Input } from 'antd';
import { MessageSquare, Plus, Shield, Unplug } from 'lucide-react';
import { deviceLinkApi, personalApi, type DeviceConsent, type DeviceLinkStatus, type PersonalDevice, errorText } from '../api';
import { useCanLinkThisComputer } from './useCanLinkThisComputer';
import { t } from '../../../i18n';
import { useCanvasStore } from '../../../stores/canvasStore';
import { MoreMenu, Row, Section, confirmDanger } from '../../ui';
import './ComputerCanvas';
import { authFetch, getApiUrl } from '../../../api';
import { parseSSE } from '../../../utils/sse';
import { LOCAL_TARGET_HEADER } from '../../../constants/routes';
import { subscribePersonalChanges } from '../shared/liveFeed';
import { COMPUTER_CANVAS } from '../../../constants/personalAgent';

/** The change-feed topic for a changed cloud screen (personal_agent/conversation/live.py). */
const COMPUTER_TOPIC = 'computer';

interface PersonalComputersProps {
  agentName: string;
  devices: PersonalDevice[];
  /** False until the cloud's device list has loaded: an empty list then means nothing. */
  devicesLoaded?: boolean;
  status?: string;
  /** What the agent is doing right now, if anything. */
  activity?: string;
  pairing: boolean;
  onPairing: (open: boolean) => void;
  onSessions: (device: PersonalDevice) => void;
  onChange: () => Promise<void>;
}

/** A long action is worth naming: it explains why the agent is waiting on this computer. */
const BUSY_NOTE_AFTER = 5;

interface DeviceNote { text: string; error?: boolean; fix?: 'permissions' | 'consent' | 'reconnect' }

/** What to say at the end of a computer's row; nothing when it is simply connected. */
function deviceNote(device: PersonalDevice, local: DeviceLinkStatus | null): DeviceNote | null {
  const link = local?.link?.device_id === device.id ? local.link : null;
  // On this computer the link itself says why the cloud cannot hear it.
  if (link && local?.state === 'unavailable') return { text: t('重新连接'), fix: 'reconnect' };
  if (link && local?.state === 'offline') return { text: t('无法连接云端，正在重试'), error: true };
  if (link && local?.state === 'error') return { text: t('连接出错，正在恢复'), error: true };
  if (!device.online) return { text: link && local?.state === 'connecting' ? t('正在连接') : t('离线') };
  if (link && local?.activity && Date.now() / 1000 - local.activity.since > BUSY_NOTE_AFTER) return { text: t('操作中') };
  if (link?.control_enabled && local?.permissions && !(local.permissions.screen && local.permissions.input)) return { text: t('授予系统权限'), fix: 'permissions' };
  if (link && !link.control_enabled && !link.sessions_enabled) return { text: local?.control_supported ? t('允许屏幕控制') : t('允许管理会话'), fix: 'consent' };
  return link || device.control_enabled ? null : { text: t('等待该电脑授权') };
}

/** The agent's own computer with its screen, then the owner's linked computers. */
export function PersonalComputers({ agentName, devices, devicesLoaded = true, status, activity, pairing, onPairing, onSessions, onChange }: PersonalComputersProps) {
  const ready = status === 'ready';
  const title = t('{name} 的电脑', { name: agentName });
  const computerNote = status === 'degraded' ? t('连接中断，正在重连') : status === 'recovering' ? t('正在恢复') : status === 'not_provisioned' ? t('等待启动') : t('正在准备');
  const canLink = useCanLinkThisComputer();
  const [local, setLocal] = useState<DeviceLinkStatus | null>(null);
  const [preview, setPreview] = useState<string>();

  // The thumbnail is read when the screen changed (the agent acted on it, or the owner handed control back), on
  // every (re)connection of the change feed, and when the page is shown again. An idle computer is never asked.
  useEffect(() => {
    if (!ready) return;
    const controller = new AbortController();
    const load = async () => {
      try { setPreview((await personalApi.preview(controller.signal)).image); } catch { /* keep the last frame */ }
    };
    void load();
    const unsubscribe = subscribePersonalChanges(signal => {
      if (signal.type === 'ready' || (signal.type === 'changed' && signal.topics.includes(COMPUTER_TOPIC))) void load();
    });
    return () => { controller.abort(); unsubscribe(); };
  }, [ready]);

  // The local backend says when this computer's link changed; a permission granted in the system settings has no
  // event of its own, so coming back to the page probes again.
  useEffect(() => {
    if (!canLink) { setLocal(null); return; }
    let live = true;
    const load = async (fresh = false) => {
      try { const status = await deviceLinkApi.status(fresh); if (live) setLocal(status); }
      catch { if (live) setLocal(null); }
    };
    const stop = followLocalLink(() => void load());
    const shown = () => { if (document.visibilityState === 'visible') void load(true); };
    document.addEventListener('visibilitychange', shown);
    window.addEventListener('focus', shown);
    return () => { live = false; stop(); document.removeEventListener('visibilitychange', shown); window.removeEventListener('focus', shown); };
  }, [canLink]);

  // "Performing an action" is named once an action has run for a while: redraw at that moment, not on a timer.
  const [, redraw] = useState(0);
  const activitySince = local?.activity?.since;
  useEffect(() => {
    if (!activitySince) return;
    const wait = (activitySince + BUSY_NOTE_AFTER) * 1000 - Date.now();
    if (wait <= 0) return;
    const timer = setTimeout(() => redraw(value => value + 1), wait + 50);
    return () => clearTimeout(timer);
  }, [activitySince]);

  // A link whose device was revoked elsewhere no longer counts: connecting again replaces it.
  // Until the cloud's list has loaded, the link is taken at its word, so a slow or failed
  // load never offers to pair this computer a second time.
  const thisDevice = local?.link && (!devicesLoaded || devices.some(d => d.id === local.link?.device_id)) ? local.link.device_id : null;
  const signedOut = local?.state === 'signed_out';
  const canPair = !!local && !signedOut && devicesLoaded && !thisDevice;

  async function connect(label: string, consent: Required<DeviceConsent>) {
    if (!local) return;
    try {
      const previous = local.link?.device_id;
      const device = await personalApi.pairDevice(label, local.platform, local.capabilities);
      try {
        setLocal(await deviceLinkApi.link({ device_id: device.id, token: device.token, name: label, ...consent }));
      } catch (exc) {
        await personalApi.revokeDevice(device.id).catch(() => undefined);
        throw exc;
      }
      // The link this computer used before is replaced; its cloud device would stay offline forever.
      if (previous && previous !== device.id) await personalApi.revokeDevice(previous).catch(() => undefined);
      onPairing(false);
      await onChange();
    } catch (exc) { message.error(errorText(exc)); }
  }

  async function updateLocal(change: Promise<DeviceLinkStatus>) {
    try { setLocal(await change); await onChange(); }
    catch (exc) { message.error(errorText(exc)); }
  }

  async function revoke(id: string) {
    try {
      await personalApi.revokeDevice(id);
      if (id === thisDevice) setLocal(await deviceLinkApi.unlink());
      await onChange();
    } catch (exc) { message.error(errorText(exc)); }
  }

  const disconnect = (device: PersonalDevice) => confirmDanger({ title: t('断开“{name}”？', { name: device.name }), content: t('重新连接需要在该电脑上操作。'), okText: t('断开'), onOk: () => revoke(device.id) });

  function menu(device: PersonalDevice): MenuProps['items'] {
    const link = device.id === thisDevice ? local?.link : null;
    const permissions = local?.permissions;
    const option = (key: string, label: string, patch: DeviceConsent, checked: boolean) => ({ key, onClick: () => void updateLocal(deviceLinkApi.consent(patch)),
      label: <span className="pa-option">{label}<Switch size="small" aria-label={label} checked={checked} /></span> });
    const missing = permissions && !(permissions.screen && permissions.input);
    return [
      ...(link && local?.control_supported ? [option('control', t('允许 {name} 控制屏幕', { name: agentName }), { control_enabled: !link.control_enabled }, link.control_enabled)] : []),
      ...(link ? [option('sessions-consent', t('允许 {name} 管理会话', { name: agentName }), { sessions_enabled: !link.sessions_enabled }, link.sessions_enabled), { type: 'divider' as const }] : []),
      ...(link && missing ? [{ key: 'permissions', icon: <Shield />, label: t('授予系统权限'), onClick: () => void updateLocal(deviceLinkApi.requestPermissions()) }] : []),
      { key: 'sessions', icon: <MessageSquare />, label: t('会话'), disabled: !device.online || !device.sessions_enabled, onClick: () => onSessions(device) },
      { type: 'divider' as const },
      { key: 'revoke', icon: <Unplug />, label: t('断开'), onClick: () => disconnect(device) },
    ];
  }
  const fixes = {
    permissions: () => void updateLocal(deviceLinkApi.requestPermissions()),
    consent: () => void updateLocal(deviceLinkApi.consent(local?.control_supported ? { control_enabled: true } : { sessions_enabled: true })),
    reconnect: () => onPairing(true),
  };
  const openComputer = () => useCanvasStore.getState().openCustom({ renderer: COMPUTER_CANVAS, title });

  if (pairing && local && !signedOut) return <PairingCard agentName={agentName} local={local} onConnect={connect} onClose={() => onPairing(false)} />;
  return <>
    <Section title={activity && ready ? title : undefined}>
      <Row title={ready && activity ? activity : title} detail={ready ? undefined : computerNote} error={status === 'degraded'}
        end={ready ? <Button size="small" aria-label={t('在右侧查看云电脑')} onClick={openComputer}>{t('打开')}</Button> : undefined} />
      {ready && <button type="button" className="pa-screen-preview" aria-label={t('打开{name}', { name: title })} onClick={openComputer}>{preview ? <img src={preview} alt={t('云电脑屏幕')} /> : <span className="jx-skeletonBlock" />}</button>}
    </Section>
    <Section title={t('你的电脑')}>
      {devices.map(device => {
        const note = deviceNote(device, device.id === thisDevice ? local : null);
        return <Row key={device.id} title={device.name} muted={!device.online} detail={note && !note.fix ? note.text : undefined} error={note?.error}
          end={note?.fix ? <Button size="small" onClick={fixes[note.fix]}>{note.text}</Button> : undefined} actions={<MoreMenu items={menu(device)} />} />;
      })}
      {signedOut && <p className="pa-muted">{t('本机登录已过期，重新登录后恢复连接')}</p>}
      {canPair && <Row icon={<Plus />} title={t('连接这台电脑')} onClick={() => onPairing(true)} />}
      {!devices.length && !canPair && !signedOut && <p className="pa-muted">{t('请在桌面客户端中连接')}</p>}
    </Section>
  </>;
}

interface PairingCardProps { agentName: string; local: DeviceLinkStatus; onConnect: (name: string, consent: Required<DeviceConsent>) => Promise<void>; onClose: () => void }

/** Link this computer: its name and what the agent may do on it. */
function PairingCard({ agentName, local, onConnect, onClose }: PairingCardProps) {
  const [name, setName] = useState(local.default_name);
  const [consent, setConsent] = useState<Required<DeviceConsent>>({ control_enabled: false, sessions_enabled: false });
  const [connecting, setConnecting] = useState(false);
  async function connect() {
    setConnecting(true);
    try { await onConnect(name.trim(), consent); } finally { setConnecting(false); }
  }
  return <div className="pa-card" role="group" aria-label={t('连接这台电脑')}>
    <header><b>{t('连接这台电脑')}</b></header>
    <Input autoFocus aria-label={t('电脑名称')} placeholder={t('电脑名称')} value={name} maxLength={100} disabled={connecting} onChange={event => setName(event.target.value)} />
    <Checkbox checked={consent.control_enabled} disabled={connecting || !local.control_supported} onChange={event => setConsent({ ...consent, control_enabled: event.target.checked })}>
      {local.control_supported ? t('允许 {name} 控制屏幕、鼠标和键盘', { name: agentName }) : t('此电脑不支持屏幕控制')}</Checkbox>
    <Checkbox checked={consent.sessions_enabled} disabled={connecting} onChange={event => setConsent({ ...consent, sessions_enabled: event.target.checked })}>{t('允许 {name} 管理本机会话', { name: agentName })}</Checkbox>
    <div className="pa-actions"><Button type="primary" loading={connecting} disabled={!name.trim()} onClick={() => void connect()}>{connecting ? t('正在连接') : t('连接')}</Button>
      <Button type="text" disabled={connecting} onClick={onClose}>{t('取消')}</Button></div>
  </div>;
}

type LinkSignal = { type: 'ready' } | { type: 'changed' };

/**
 * Hear this computer's link status change, from the local backend the desktop app started. `onChange` runs on
 * every (re)connection and on every change; the caller reads the status itself. Returns the stop function.
 */
function followLocalLink(onChange: () => void): () => void {
  const controller = new AbortController();
  void (async () => {
    let failures = 0;
    while (!controller.signal.aborted) {
      try {
        const response = await authFetch(getApiUrl() + '/v1/device-link/events', {
          signal: controller.signal, headers: { Accept: 'text/event-stream', [LOCAL_TARGET_HEADER]: 'local' },
        });
        if (!response.ok) throw new Error('device-link events: ' + response.status);
        for await (const signal of parseSSE<LinkSignal>(response)) {
          if (signal.type === 'ready') failures = 0;
          onChange();
        }
      } catch { /* reconnect below */ }
      if (controller.signal.aborted) return;
      // The local backend restarts with the app: come back sooner after a brief drop than after repeated failures.
      const delay = Math.min(1000 * 2 ** failures++, 30_000);
      await new Promise<void>(resolve => {
        const timer = setTimeout(done, delay);
        function done() { clearTimeout(timer); controller.signal.removeEventListener('abort', done); resolve(); }
        controller.signal.addEventListener('abort', done, { once: true });
      });
    }
  })();
  return () => controller.abort();
}

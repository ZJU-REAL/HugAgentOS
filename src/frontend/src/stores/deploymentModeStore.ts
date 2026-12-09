import { create } from 'zustand';

import { setCapabilityPlaneReady, setHybridDual } from '../api';

/**
 * Desktop deployment-mode signal.
 *
 * The desktop shell injects ``window.__HG_DESKTOP__`` into the served
 * ``index.html``, so the running shape (provision mode, backend bases) is known
 * synchronously before any store or effect runs. On the web the global is
 * absent and ``isDesktop`` stays false. Used to hide the cloud-only "我的空间"
 * (My Space) entry when running against the local backend.
 *
 * In dual mode the shell also pushes readiness of the local execution plane
 * over ``/__desktop/events`` (a WebSocket where the shell offers one, else SSE): ``localReady`` flips once the cloud identity
 * has been bridged to the local backend, i.e. once local-routed requests can
 * be served.
 */
interface DesktopBoot {
  provision_mode?: string;
  active_local?: boolean;
  server_base?: string;
  local_base?: string;
  /** The shell also serves the status frames over ``/__desktop/events/socket``. */
  events_socket?: boolean;
}

export interface DesktopUpdateStatus {
  available_version: string | null;
  busy: boolean;
}

interface DesktopEvent extends Partial<LocalServiceState> {
  update?: DesktopUpdateStatus;
  bridge?: { identity_ready?: boolean; capabilities_ready?: boolean; models_ready?: boolean; error?: string | null; retrying?: boolean };
  service?: { phase?: string; message?: string; progress?: number; ready?: boolean };
}

/** 本机服务自己的安装/启动状态，能力同步等待期间用它说明「在等什么」。 */
export interface LocalServiceState {
  phase: string;
  message: string;
  progress: number;
  ready: boolean;
}

declare global {
  interface Window {
    __HG_DESKTOP__?: DesktopBoot;
  }
}

interface DeploymentModeState {
  desktopUpdate: DesktopUpdateStatus | null;
  isDesktop: boolean;
  activeLocal: boolean;
  /** 初始化选定的运行形态：'local_only' | 'cloud_only' | 'dual'（web 上为空串）。 */
  provisionMode: string;
  /** 壳当前指向的后端根地址（本机模式为 http://127.0.0.1:32101，云端/双模式为云端地址；web 上为空串）。 */
  serverBase: string;
  /** 本机后端固定基址（http://127.0.0.1:32101；web 上为空串）。 */
  localBase: string;
  loaded: boolean;
  /** 双模式：本机执行面已认出当前云端身份，本机路由可用。 */
  localReady: boolean;
  capabilitiesReady: boolean;
  modelsReady: boolean;
  capabilityGateOpen: boolean;
  /** 本次会话的能力同步页已放行过一次：之后本机掉线/出错只影响本机文件夹对话，不再挡住整个云端工作台。 */
  capabilitySynced: boolean;
  partialCapabilities: boolean;
  capabilitySyncError: string | null;
  /** 上面的错误壳还在自动重试，不需要用户处理。 */
  capabilitySyncRetrying: boolean;
  localService: LocalServiceState | null;
}

export interface ProjectCreationTargets {
  cloud: boolean;
  local: boolean;
}

/**
 * Project creation follows the provisioned desktop capability set.
 * Unknown/legacy desktop modes stay cloud-only as the safe fallback; the web
 * application has no local-folder picker and is therefore cloud-only too.
 */
export function projectCreationTargets(
  isDesktop: boolean,
  provisionMode: string,
): ProjectCreationTargets {
  if (!isDesktop) return { cloud: true, local: false };
  if (provisionMode === 'local_only') return { cloud: false, local: true };
  if (provisionMode === 'dual') return { cloud: true, local: true };
  return { cloud: true, local: false };
}

function bootState(): DeploymentModeState {
  const boot = typeof window !== 'undefined' ? window.__HG_DESKTOP__ : undefined;
  if (!boot) {
    return {
      desktopUpdate: null,
      isDesktop: false,
      activeLocal: false,
      provisionMode: '',
      serverBase: '',
      localBase: '',
      loaded: true,
      localReady: false,
      capabilitiesReady: false,
      modelsReady: false,
      capabilityGateOpen: true,
      capabilitySynced: false,
      partialCapabilities: false,
      capabilitySyncError: null,
      capabilitySyncRetrying: false,
      localService: null,
    };
  }
  return {
    desktopUpdate: null,
    isDesktop: true,
    activeLocal: !!boot.active_local,
    provisionMode: boot.provision_mode || '',
    serverBase: (boot.server_base || '').replace(/\/+$/, ''),
    localBase: (boot.local_base || '').replace(/\/+$/, ''),
    loaded: true,
    localReady: false,
    capabilitiesReady: false,
    modelsReady: false,
    capabilityGateOpen: true,
    capabilitySynced: false,
    partialCapabilities: false,
    capabilitySyncError: null,
    capabilitySyncRetrying: false,
    localService: null,
  };
}

const initial = bootState();
// 混合路由开关：双模式下 api.ts 按项目/会话打 x-hugagent-target 头。
setHybridDual(initial.provisionMode === 'dual');

export const useDeploymentModeStore = create<DeploymentModeState>(() => initial);

/**
 * The desktop window is served by a plain-HTTP loopback proxy: the engine allows six HTTP/1.1
 * connections per origin, and every request held open takes one from the user's own calls
 * (answering a question once queued behind long-polls). Long-lived streams hold connections
 * only briefly when this is true.
 */
export const connectionLimited = () => useDeploymentModeStore.getState().isDesktop;

/** Desktop local + cloud mode. Fixed at startup (web boots with an empty provisionMode), same answer as isHybridDual(). */
export const useHybridDualMode = () => useDeploymentModeStore(s => s.provisionMode === 'dual');

/**
 * Follow the shell's status frames; each is the full state, so a lost frame or a reconnect is
 * harmless. A WebSocket stays out of the connection budget (see connectionLimited). Shells that
 * do not announce the socket, or a socket that never opens, use SSE.
 */
function followDesktopEvents(onFrame: (data: string) => void, socket: boolean): () => void {
  let closed = false;
  let source: EventSource | undefined;
  let current: WebSocket | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let everOpened = false;
  let failures = 0;
  const followSse = () => {
    if (closed || typeof EventSource === 'undefined') return;
    // EventSource 自带断线重连。
    source = new EventSource('/__desktop/events');
    source.onmessage = message => onFrame(message.data);
  };
  const connect = () => {
    if (closed) return;
    const url = new URL('/__desktop/events/socket', location.href);
    url.protocol = url.protocol.replace('http', 'ws');
    current = new WebSocket(url);
    current.onopen = () => { everOpened = true; failures = 0; };
    current.onmessage = message => { if (typeof message.data === 'string') onFrame(message.data); };
    current.onclose = () => {
      current = undefined;
      if (closed) return;
      if (!everOpened) { followSse(); return; }
      timer = setTimeout(connect, Math.min(500 * 2 ** failures++, 10_000));
    };
  };
  if (socket && typeof WebSocket !== 'undefined') connect();
  else followSse();
  return () => {
    closed = true;
    clearTimeout(timer);
    source?.close();
    current?.close();
  };
}

if (initial.isDesktop) {
  const stop = followDesktopEvents(handleDesktopFrame, !!window.__HG_DESKTOP__?.events_socket);
  import.meta.hot?.dispose(stop);
}

function handleDesktopFrame(data: string) {
  try {
    const status = JSON.parse(data) as DesktopEvent;
    if (status.update) {
      const previous = useDeploymentModeStore.getState().desktopUpdate;
      if (previous?.available_version !== status.update.available_version ||
          previous?.busy !== status.update.busy) {
        useDeploymentModeStore.setState({ desktopUpdate: status.update });
      }
    }
    if (initial.provisionMode !== 'dual') {
      if (initial.provisionMode === 'local_only') {
        const service = status.service ?? status;
        const localService: LocalServiceState = {
          phase: service.phase || '', message: service.message || '',
          progress: service.progress ?? 0, ready: !!service.ready,
        };
        const previous = useDeploymentModeStore.getState().localService;
        if (localService.phase !== previous?.phase || localService.message !== previous?.message ||
            localService.progress !== previous?.progress || localService.ready !== previous?.ready) {
          useDeploymentModeStore.setState({localService, localReady:localService.ready});
        }
      }
      return;
    }
    const localReady = !!status.bridge?.identity_ready;
    const capabilitiesReady = !!status.bridge?.capabilities_ready;
    const modelsReady = !!status.bridge?.models_ready;
    const capabilitySyncError = status.bridge?.error || null;
    const capabilitySyncRetrying = !!status.bridge?.retrying;
    // Tauri's published protocol flattens the service; Electron nests it.
    const service = status.service ?? status;
    const localService: LocalServiceState = {
      phase: service.phase || '',
      message: service.message || '',
      progress: service.progress ?? 0,
      ready: !!service.ready,
    };
    const previous = useDeploymentModeStore.getState();
    const serviceChanged = localService.phase !== previous.localService?.phase
      || localService.message !== previous.localService?.message
      || localService.progress !== previous.localService?.progress
      || localService.ready !== previous.localService?.ready;
    if (capabilitiesReady !== previous.capabilitiesReady) setCapabilityPlaneReady(capabilitiesReady);
    if (serviceChanged || localReady !== previous.localReady || capabilitiesReady !== previous.capabilitiesReady
        || modelsReady !== previous.modelsReady || capabilitySyncError !== previous.capabilitySyncError
        || capabilitySyncRetrying !== previous.capabilitySyncRetrying) {
      useDeploymentModeStore.setState({ localReady, capabilitiesReady, modelsReady, capabilitySyncError,
        capabilitySyncRetrying, localService,
        // 同步页只挡首次同步：放行后本机身份丢失/本机服务出错，云端工作台照常可用，
        // 状态改由本机文件夹对话里的提示呈现（components/desktop/hybrid）。
        ...(!localReady && !previous.capabilitySynced ? { capabilityGateOpen: true, partialCapabilities: false } : {}),
      });
    }
  } catch {
    /* 非 JSON 帧（心跳）忽略 */
  }
}

/** 能力同步完成（或用户选择带着部分能力继续）：放行工作台，本次会话不再因本机状态回到同步页。 */
export function openWorkspaceAfterSync(partial: boolean) {
  useDeploymentModeStore.setState({ capabilityGateOpen: false, partialCapabilities: partial, capabilitySynced: true });
}

/**
 * 站点等对外链接的稳定源：壳当前指向的后端地址。
 *
 * 桌面窗口的 origin 是随机端口的本地反代——每次启动都变、仅本机可达，任何相对
 * 路径都会解析成它，写进链接或另开标签都只有本机打得开。所以对外链接一律用这里
 * 的绝对地址：双模式为云端域名，LocalOnly 形态下 serverBase 本身即本机地址，
 * web 端就是页面 origin（本来就是真实后端域名）。
 */
export function stablePublicOrigin(): string {
  const { isDesktop, serverBase } = useDeploymentModeStore.getState();
  if (!isDesktop) return window.location.origin;
  return serverBase;
}

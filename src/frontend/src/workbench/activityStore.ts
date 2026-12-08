import {sourceTargets, type WorkbenchSource} from './sourceIdentity';
import {identityKey} from './invalidation';
import { useEffect } from 'react';
import { create } from 'zustand';
import { useDeploymentModeStore } from '../stores/deploymentModeStore';
import type { RequestTarget } from '../api';
import { useAuthStore } from '../stores/authStore';
import { useApplicationDirectory } from './catalog';
import { activityRequest } from './activityApi';
import { onLocalPlaneReady } from '../stores/localReadyHub';

export interface ActivityProjection {
  badges: Record<string, {count: number}>;
  notifications: {id: string; applicationKey: string; title: string; body: string; source?: RequestTarget}[];
  background: {resourceId: string; applicationKey: string; instanceId: string; expiresAt: number; source?: RequestTarget}[];
}
const empty = (): ActivityProjection => ({badges: {}, notifications: [], background: []});
const state = create<ActivityProjection & {userId?: string; error: boolean}>(() => ({...empty(), error: false}));
let request: AbortController | undefined;
/** A source-limited refresh runs beside a full one: the full one may predate local readiness. */
let partial: AbortController | undefined;
let timer: ReturnType<typeof setTimeout> | undefined;
let consumers = 0;
let owner: string | undefined;
/** Last good projection per source, so one source can refresh without refetching the other. */
let bySource: Partial<Record<WorkbenchSource, ActivityProjection>> = {};
let failed = new Set<WorkbenchSource>();

/** Sources that can answer now: in dual mode the local plane is skipped until it is ready. */
function readySources(): WorkbenchSource[] {
  const mode = useDeploymentModeStore.getState();
  return sourceTargets(mode).filter(source => !(source === 'local' && mode.provisionMode === 'dual' && !mode.localReady));
}
function publish(userId: string | undefined) {
  const merged = empty();
  const sources = readySources();
  for (const source of sources) {
    const value = bySource[source];
    if (!value) continue;
    Object.assign(merged.badges, value.badges);
    merged.notifications.push(...value.notifications);
    merged.background.push(...value.background);
  }
  state.setState({...merged, userId, error: sources.some(source => failed.has(source))});
}

/** Reload activity. `only` limits the refresh to those sources (the others keep their last result);
 * `background` marks timer polls so they never count as user activity. */
export function reloadActivity(options?: {only?: WorkbenchSource[]; background?: boolean}) {
  const userId = useAuthStore.getState().authUser?.user_id;
  if (identityKey() !== owner) {
    request?.abort(); request = undefined; partial?.abort(); partial = undefined;
    bySource = {}; failed = new Set();
    state.setState({...empty(), userId, error: false});
  }
  owner = identityKey();
  if (!userId) return;
  const sources = readySources().filter(source => !options?.only || options.only.includes(source) || !bySource[source]);
  if (!sources.length) { publish(userId); return; }
  const controller = new AbortController();
  if (options?.only) { partial?.abort(); partial = controller; }
  else { request?.abort(); partial?.abort(); request = controller; }
  void Promise.allSettled(sources.map(async source => {
    const result = await activityRequest<ActivityProjection>('/v1/workbench/me/activity', 'GET',
      undefined, controller.signal, source, undefined, options?.background);
    if (!result.badges || !Array.isArray(result.notifications) || !Array.isArray(result.background)) throw new Error();
    return {...result, notifications: result.notifications.map(n => ({...n, source})),
      background: result.background.map(b => ({...b, source}))};
  })).then(results => {
    if (controller.signal.aborted || owner !== identityKey()) return;
    if (request === controller) request = undefined;
    if (partial === controller) partial = undefined;
    results.forEach((result, index) => {
      const source = sources[index];
      if (result.status === 'fulfilled') { bySource[source] = result.value; failed.delete(source); }
      else failed.add(source);
    });
    publish(userId);
  });
}
/** 15 s while the projection changes or an application runs in the background; while nothing
 * changes the gap doubles up to 60 s. Hidden pages make no requests; returning looks once at once. */
const ACTIVITY_POLL_MS = 15_000;
const ACTIVITY_IDLE_POLL_MS = 60_000;
/** visibilitychange and focus arrive together when switching back: count them as one return. */
const RETURN_DEDUPE_MS = 2_000;
let pollDelay = ACTIVITY_POLL_MS;
let lastTickProjection = '';
let lastReturn = 0;
const pageVisible = () => document.visibilityState !== 'hidden';
const projectionKey = () => {
  const {badges, notifications, background} = state.getState();
  return JSON.stringify([badges, notifications, background]);
};
function schedulePoll() {
  clearTimeout(timer);
  timer = consumers && pageVisible() ? setTimeout(pollTick, pollDelay) : undefined;
}
function pollTick() {
  const key = projectionKey();
  const live = state.getState().background.length > 0;
  pollDelay = key === lastTickProjection && !live ? Math.min(pollDelay * 2, ACTIVITY_IDLE_POLL_MS) : ACTIVITY_POLL_MS;
  lastTickProjection = key;
  reloadActivity({background: true});
  schedulePoll();
}
const reloadOnReturn = () => {
  if (pageVisible()) {
    pollDelay = ACTIVITY_POLL_MS;
    if (Date.now() - lastReturn >= RETURN_DEDUPE_MS) { lastReturn = Date.now(); reloadActivity(); }
  }
  schedulePoll();
};
// The local plane came up: refresh only its half (rising edge, debounced by the hub).
onLocalPlaneReady('local', () => { if (consumers) reloadActivity({only: ['local'], background: true}); });
// Going down needs no request: drop the local half from the published projection.
useDeploymentModeStore.subscribe((next, previous) => {
  if (consumers && previous.localReady && !next.localReady && owner === identityKey()) publish(state.getState().userId);
});

export function useActivity() {
  const userId = useAuthStore(s => s.authUser?.user_id);
  const catalog = useApplicationDirectory();
  // localReady is not a dependency: its rising edge arrives through localReadyHub.
  const mode = useDeploymentModeStore(s => s.provisionMode + ':' + s.isDesktop);
  const current = state();
  useEffect(() => {
    if (consumers++ === 0) {
      reloadActivity(); lastReturn = Date.now(); pollDelay = ACTIVITY_POLL_MS;
      window.addEventListener('focus', reloadOnReturn); document.addEventListener('visibilitychange', reloadOnReturn);
      schedulePoll();
    } else if (owner !== identityKey()) reloadActivity();
    return () => {
      if (--consumers === 0) {
        request?.abort(); request = undefined; partial?.abort(); partial = undefined; clearTimeout(timer); timer = undefined;
        window.removeEventListener('focus', reloadOnReturn); document.removeEventListener('visibilitychange', reloadOnReturn);
      }
    };
  }, [userId, mode]);
  if (current.userId !== userId || catalog.userId !== userId || catalog.error) return {...empty(), error: current.error};
  const visible = new Set(catalog.items.filter(i => i.availability.available).map(i => i.applicationKey));
  return {
    badges: Object.fromEntries(Object.entries(current.badges).filter(([key]) => visible.has(key))),
    notifications: current.notifications.filter(n => visible.has(n.applicationKey)),
    background: current.background.filter(b => visible.has(b.applicationKey)),
    error: current.error,
  };
}

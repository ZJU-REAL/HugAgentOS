import { applicationOrigin, validOrigin } from './sourceIdentity';
import { useEffect } from 'react';
import { create } from 'zustand';
import { useAuthStore } from '../stores/authStore';
import { connectionLimited, useDeploymentModeStore } from '../stores/deploymentModeStore';
import type { ExternalApplication } from './externalApi';
import {workbenchFetch, setHostedWorkbenchOrigin} from './sourceRequest';
import {workbenchRequest} from './sourceRequest';
import {identityKey,reconcileWorkbenchSessions,subscribeDirectoryInvalidation} from './invalidation';
import {onLocalPlaneReady} from '../stores/localReadyHub';
import {pageVisible} from '../utils/pageVisibility';
import {sourceTargets, type WorkbenchOrigin, type WorkbenchSource, type SourceFailure} from './sourceIdentity';

/** Back-off between directory refreshes after consecutive failures: 1 min doubling up to 10 min. */
const directoryPollDelay = (failures: number) => Math.min(60000 * 2 ** Math.min(failures, 4), 600000);

export interface CatalogItem extends Omit<ExternalApplication, 'revision'> {
  revision: number | string;
  legacy?: boolean;
  origin?: WorkbenchOrigin;
  binding?: {installId:string;packageRevision:string;slug:string;executionScope:WorkbenchSource;origin:WorkbenchOrigin};
  availability: { available: boolean; reason: string | null };
  navigation: { defaultPinned: boolean; forced: boolean };
}
export interface LayoutPolicy { revision: number; defaultPinned: string[]; forced: string[]; hidden?: string[] }
interface CatalogState {
  userId?: string; contextId: string; items: CatalogItem[]; policy: LayoutPolicy;
  loading: boolean; error: string; sourceErrors: SourceFailure[]; identity:string; revision:string;
}
const emptyPolicy: LayoutPolicy = { revision: 0, defaultPinned: [], forced: [] };
const useDirectory = create<CatalogState>(() => ({
  identity:'',revision:'',contextId:'', items: [], policy: emptyPolicy, loading: true, error: '', sourceErrors:[],
}));
let request: AbortController | undefined;
let owner = '';
let consumers = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
let unsubscribe: (()=>void) | undefined;
let failures=0;
let events:AbortController|undefined;
let invalidationUnsubscribe:(()=>void)|undefined;
let snapshots: Partial<Record<WorkbenchSource, SourceDirectory>> = {};
function context() {
  const mode=useDeploymentModeStore.getState();
  const userId=useAuthStore.getState().authUser?.user_id;
  return {mode,userId, id:identityKey()};
}
function failure(source:WorkbenchSource, error:unknown):SourceFailure {
  const value=error as {message?:string;status?:number;payload?:{detail?:{code?:string}}};
  const code=value.payload?.detail?.code || (value.status===401 ? 'authentication_required' :
    value.message?.includes('execution_plane_not_ready') ? 'execution_plane_not_ready' :
    value.message?.includes('origin_mismatch') ? 'origin_mismatch' : 'origin_unavailable');
  return {source,code};
}
/** Reload the directory (all sources). Safe to pass straight to onClick/onRetry. */
export function reloadDirectory():Promise<void> { return reloadSources(); }
/** `only` refreshes those sources and keeps the others' last snapshot (and last error). */
async function reloadSources(options?:{only?:WorkbenchSource[]}) {
  const current=context();
  // Never let a partial reload cancel a full one in flight: widen it instead.
  if(options?.only && request && !request.signal.aborted)options=undefined;
  request?.abort();
  const controller = new AbortController();
  request = controller;
  if(owner!==current.id) {
    owner=current.id; snapshots={}; events?.abort();events=undefined;failures=0; setHostedWorkbenchOrigin();
    useDirectory.setState({userId:current.userId,contextId:current.id,identity:identityKey(),revision:'',items:[],policy:emptyPolicy,loading:true,error:'',sourceErrors:[]});
  } else useDirectory.setState({loading:true});
  if(!current.userId || useAuthStore.getState().loggingOut){
   events?.abort();events=undefined;clearTimeout(timer);snapshots={};
   useDirectory.setState({items:[],policy:emptyPolicy,loading:false,error:'',sourceErrors:[],revision:''});return;
  }
  const sources=sourceTargets(current.mode);
  const previousErrors=useDirectory.getState().sourceErrors;
  const carried=(source:WorkbenchSource)=>previousErrors.find(error=>error.source===(snapshots[source]?.origin.kind ?? source));
  const skip=sources.map(source=>!!options?.only && !options.only.includes(source) && !!snapshots[source]);
  const results=await Promise.allSettled(sources.map((source,index)=>!skip[index] ? sourceDirectory(source,controller.signal,snapshots[source])
    : carried(source) ? Promise.reject(CARRIED) : Promise.resolve(snapshots[source]!)));
  if(controller.signal.aborted || context().id!==current.id)return;
  if(request===controller)request=undefined;
  const errors:SourceFailure[]=[];
  const items:CatalogItem[]=[];
  results.forEach((result,index)=>{
    const source=sources[index];
    if(result.status==='fulfilled')snapshots[source]=result.value;
    else if(result.reason===CARRIED)errors.push(carried(source)!);
    else {
      errors.push(failure(snapshots[source]?.origin.kind ?? source,result.reason));
      const error=result.reason as {status?:number};
      if((error.status && error.status<500) || errors.at(-1)?.code==='origin_mismatch') delete snapshots[source];
    }
    const snapshot=snapshots[source];
    if(!snapshot)return;
    const unavailable=result.status==='rejected';
    for(const item of snapshot.items) {
      if(sources.length>1 && source==='local' && item.declaration.target.kind!=='plugin')continue;
      if(unavailable && item.declaration.target.kind!=='plugin')continue;
      const projected=projectedSource(item,typeof navigator==='undefined'||navigator.onLine);
      items.push(unavailable ? {...projected,availability:{available:false,reason:errors.at(-1)!.code}} : projected);
    }
  });
  const primary=snapshots[sources[0]];
  const visible=new Set(items.map(item=>item.applicationKey));
  const policy=primary ? {
    ...primary.policy,
    defaultPinned:[...new Set(sources.flatMap(source=>snapshots[source]?.policy.defaultPinned || []))].filter(key=>visible.has(key)),
    forced:[...new Set(sources.flatMap(source=>snapshots[source]?.policy.forced || []))].filter(key=>visible.has(key)),
  } : emptyPolicy;
  reconcileWorkbenchSessions(items);
  useDirectory.setState({userId:current.userId,contextId:current.id,identity:identityKey(),revision:JSON.stringify(sources.map(source=>snapshots[source]?.revision)),items,policy,loading:false,
    error:errors.length===sources.length?'应用目录加载失败':'',sourceErrors:errors});
  failures=errors.length?failures+1:0;
  if(!events && !errors.length && pageVisible())watchRevisions(current.id,sources);
  // The revision long-poll keeps a healthy directory fresh; the timer is only the fallback
  // while it is not running (a source failed, or the stream ended), with back-off.
  scheduleFallback();
}
const CARRIED=Symbol('carried-source-error');
function scheduleFallback(){
  clearTimeout(timer);timer=undefined;
  if(consumers && !events && pageVisible())timer=setTimeout(reloadWhenVisible,directoryPollDelay(failures));
}
/** Where connections are limited, revisions are checked with wait=0 at this interval instead of
 *  holding a 25 s long-poll per source (see connectionLimited). */
const LIMITED_REVISION_CHECK_MS = 30000;
function pause(ms:number,signal:AbortSignal){
  return new Promise<void>(resolve=>{
    const done=()=>{clearTimeout(wait);signal.removeEventListener('abort',done);resolve();};
    const wait=setTimeout(done,ms);
    signal.addEventListener('abort',done,{once:true});
  });
}
function watchRevisions(id:string,sources:WorkbenchSource[]){
  const watcher=new AbortController();events=watcher;
  const limited=connectionLimited();
  void Promise.allSettled(sources.map(async source=>{
    while(!watcher.signal.aborted && context().id===id){
      const revision=snapshots[source]?.revision;if(!revision)return;
      const result=await workbenchRequest<{data:{revision:string}}>('/v1/workbench/catalog/events?revision='+encodeURIComponent(revision)+(limited?'&wait=0':''),
        {signal:watcher.signal,background:true},source);
      if(result?.data?.revision && result.data.revision!==revision)await reloadSources({only:[source]});
      else if(limited)await pause(LIMITED_REVISION_CHECK_MS,watcher.signal);
    }
  })).finally(()=>{
    if(events!==watcher)return;
    events=undefined;
    // The stream ended on its own (error, source down): fall back to the timer.
    if(!watcher.signal.aborted)scheduleFallback();
  });
}
function reloadWhenVisible(){
  if(!pageVisible())return; // the visibility listener reloads on return
  void reloadDirectory();
}
// Hidden: stop the long-poll and the timer. Visible again: one reload restarts both.
function onVisibility(){
  if(pageVisible()){void reloadDirectory();return;}
  events?.abort();events=undefined;clearTimeout(timer);timer=undefined;
}
// Window focus without a visibility change (desktop app switching): only reload when the
// long-poll is not keeping the directory fresh and nothing is already loading.
function onFocus(){if(!events && !useDirectory.getState().loading)void reloadDirectory();}
function onNetwork(){void reloadDirectory();}
// The local plane came up: refresh only its source (rising edge, debounced by localReadyHub).
// The long-poll restarts too, now including the local source.
onLocalPlaneReady('local',()=>{if(!consumers)return;events?.abort();events=undefined;void reloadSources({only:['local']});});
export function useApplicationDirectory() {
  const userId = useAuthStore(s => s.authUser?.user_id);
  const mode=useDeploymentModeStore(s=>s.provisionMode);
  const server=useDeploymentModeStore(s=>s.serverBase);
  const state = useDirectory();
  useEffect(() => {
    const first = consumers++ === 0;
    if (first) {
      window.addEventListener('focus', onFocus);
      window.addEventListener('online', onNetwork);
      window.addEventListener('offline', onNetwork);
      document.addEventListener('visibilitychange', onVisibility);
      invalidationUnsubscribe=subscribeDirectoryInvalidation(()=>void reloadDirectory());
      unsubscribe=useDeploymentModeStore.subscribe((next,previous)=>{
        // Rising localReady goes through localReadyHub. Falling needs no cloud request:
        // the local source fails before sending and its applications turn unavailable.
        if(next.localBase!==previous.localBase)void reloadDirectory();
        else if(previous.localReady && !next.localReady){events?.abort();events=undefined;void reloadSources({only:['local']});}
      });
    }
    if (first || owner !== context().id) void reloadDirectory();
    return () => {
      if (--consumers === 0) {
        window.removeEventListener('focus', onFocus);
        window.removeEventListener('online', onNetwork);
        window.removeEventListener('offline', onNetwork);
        document.removeEventListener('visibilitychange', onVisibility);
        clearTimeout(timer); events?.abort();events=undefined;invalidationUnsubscribe?.(); unsubscribe?.(); unsubscribe=undefined;
        request?.abort(); request = undefined;
      }
    };
  }, [userId,mode,server]);
  return state.contextId===context().id ? state : {
    userId,identity:identityKey(),revision:'',contextId:context().id,items:[],policy:emptyPolicy,loading:true,error:'',sourceErrors:[],
  };
}

export interface SourceDirectory { items: CatalogItem[]; policy: LayoutPolicy; origin: WorkbenchOrigin; revision: string }
async function sourceDirectory(source: WorkbenchSource, signal: AbortSignal, previous?: SourceDirectory): Promise<SourceDirectory> {
  const response = await workbenchFetch('/v1/workbench/catalog', { signal, cache: 'no-cache', headers: previous ? { 'If-None-Match': '"' + previous.revision + '"' } : {} }, source);
  if (response.status === 304 && previous) return previous;
  if (!response.ok) throw Object.assign(new Error('origin_unavailable'), { status: response.status });
  const value = (await response.json() as { data: SourceDirectory }).data;
  const webPrimary = !useDeploymentModeStore.getState().isDesktop;
  if (!Array.isArray(value?.items) || !value.policy || typeof value.revision !== 'string' || !validOrigin(value.origin) || (!webPrimary && value.origin.kind !== source))
    throw new Error(source + ':origin_mismatch');
  const executionSource = value.origin.kind;
  for (const item of value.items) {
    if (item.declaration.target.kind !== 'plugin') continue;
    const keyOrigin = applicationOrigin(item.applicationKey);
    if (!keyOrigin || keyOrigin.kind !== executionSource || keyOrigin.id !== value.origin.id || item.origin?.id !== keyOrigin.id || item.origin.kind !== executionSource || item.binding?.origin?.id !== keyOrigin.id || item.binding.executionScope !== executionSource)
      throw new Error(source + ':installation_binding_invalid');
  }
  if (webPrimary && !signal.aborted) setHostedWorkbenchOrigin(value.origin);
  return value;
}
function projectedSource(item: CatalogItem, online: boolean): CatalogItem {
  return item.declaration.availability?.requiresOnline && !online ? { ...item, availability: { available: false, reason: 'online_required' } } : item;
}

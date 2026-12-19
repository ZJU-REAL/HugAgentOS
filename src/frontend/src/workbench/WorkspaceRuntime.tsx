import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {useLocation,useNavigationType} from 'react-router';
import {getLang,t} from '../i18n';
import {useUIStore} from '../stores/uiStore';
import {systemPrefersDark} from '../theme';
import {navigateTo,pathForPanel} from '../routing/navigation';
import {useApplicationDirectory,type CatalogItem} from './catalog';
import {workbenchRequest} from './sourceRequest';
import {applicationRoute,openWorkspaceApplication,ownApplicationPath} from './workspaceNavigation';
import {PluginWorkspaceFrame,type WorkspaceLaunch} from './PluginWorkspaceFrame';
import {WorkspaceInstances,type InstanceActions} from './lifecycle/WorkspaceInstances';
import type {ApplicationInstance,InstanceIdentity} from './lifecycle/instancePool';
import type {StateExtension} from './stateExtension';
import type {WorkspaceExtension,WorkspaceRoute} from './workspaceBridge';
import {identityKey,createSessionRegistration} from './invalidation';
import {createResourceExtension,type ResourceBinding,type ResourceRequest} from './resourceExtension';
import { type ReactNode } from 'react';
import { ActivityControls } from './ActivityControls';
import { createActivityExtension, type ActivityContext, activityPermissions } from './activityApi';
import { useActivityGrants } from './useActivityGrants';
import {applicationText} from './externalApi';
import {sourceLabel} from './sourceIdentity';
import {combineExtensions} from './combineExtensions';
import { HostButton } from './ui';
import type { ApplicationDeclaration } from '@hugagent/workbench-protocol';
import {X} from 'lucide-react';
import {FrameTop,IconButton} from '../components/ui';
import './workspace.css';

interface RuntimeDocument {launch:WorkspaceLaunch;item:CatalogItem}
/** Mounted beside the keyed business panel, across all builtin and application routes. */
export function WorkspaceRuntime(){
 const location=useLocation();const navigationType=useNavigationType();const catalog=useApplicationDirectory();
 const route=applicationRoute(location.pathname,location.search,location.hash);
 const item=catalog.items.find(value=>value.applicationKey===route?.applicationKey);
 const ownerScope=identityKey();
 const routes=useRef(new Map<string,WorkspaceRoute>());
 const routeKey=route?.applicationKey;
 const currentRoute=useMemo<WorkspaceRoute>(()=>({path:route?.path??'/',requestId:typeof location.state?.workspaceRequestId==='string'?location.state.workspaceRequestId:'host:'+location.key}),[route?.path,location.key,location.state]);
 useEffect(()=>{if(routeKey)routes.current.set(routeKey,currentRoute);},[routeKey,currentRoute]);
 const views=item?.declaration.views??[];
 const view=selectedWorkspaceView(views,route?.path??'/');
 const binding=item?.binding;
 const active=item?.availability.available&&item.declaration.target.kind==='plugin'&&binding&&catalog.userId?{
  identity:{userId:catalog.userId,applicationKey:item.applicationKey,installId:binding.installId,packageRevision:binding.packageRevision,executionScope:binding.executionScope,origin:binding.origin.id,workspace:'main'},
  keepAlive:item.declaration.lifecycle?.keepAlive,stateSchemaVersion:item.declaration.lifecycle?.stateSchemaVersion,moduleId:view?.moduleId||item.declaration.target.moduleId,
 }:null;
 const register=useMemo(()=>createSessionRegistration(ownerScope),[ownerScope]);
 const load=useCallback(async(identity:InstanceIdentity,signal:AbortSignal,instanceId:string,moduleId?:string):Promise<RuntimeDocument>=>{
  const item=catalog.items.find(value=>value.applicationKey===identity.applicationKey);
  if(!item?.binding)throw new Error('application_unavailable');
  const response=await workbenchRequest<{data:WorkspaceLaunch}>('/v1/workbench/applications/'+encodeURIComponent(identity.applicationKey)+'/launch?moduleId='+encodeURIComponent(moduleId??'')+'&instanceId='+encodeURIComponent(instanceId),{method:'POST',body:'{}',signal},item.binding.executionScope);
  const launch=response.data;
  if(launch.applicationKey!==identity.applicationKey||launch.context.applicationKey!==identity.applicationKey||launch.binding.installId!==identity.installId||launch.binding.packageRevision!==identity.packageRevision||launch.binding.origin.id!==identity.origin||launch.binding.executionScope!==identity.executionScope||launch.module.id!==moduleId||launch.module.surface!=='workspace')throw new Error('installation_binding_invalid');
  return {launch:{...launch,context:{...launch.context,instanceId}},item};
 },[catalog.items]);
 return <><WorkspaceInstances active={active} ownerScope={ownerScope} load={load}
  validate={entry=>catalog.loading||!!catalog.items.find(value=>value.applicationKey===entry.identity.applicationKey&&value.availability.available&&value.binding?.installId===entry.identity.installId&&value.binding.origin.id===entry.identity.origin)}
  register={register} onDispose={()=>{}} onBlocked={current=>{
   if(current)openWorkspaceApplication(current.applicationKey,routes.current.get(current.applicationKey)?.path??'/');
  }} render={(entry,state,actions)=><RuntimeFrame entry={entry} state={state} actions={actions} ownerScope={ownerScope}
   active={entry.identity.applicationKey===route?.applicationKey&&entry.status!=='suspended'}
   hostNavigation={navigationType==='POP'||typeof location.state?.workspaceRequestId!=='string'} route={entry.identity.applicationKey===route?.applicationKey?currentRoute:routes.current.get(entry.identity.applicationKey)??{path:'/',requestId:'host:initial'}} />}/></>;
}
function RuntimeFrame({entry,state,actions,route,ownerScope,active,hostNavigation}:{active:boolean;hostNavigation:boolean;entry:ApplicationInstance<RuntimeDocument>;state:StateExtension;actions:InstanceActions;route:WorkspaceRoute;ownerScope:string}){
 const [resourceId,setResourceId]=useState<string|undefined>();
 const {launch,item}=entry.value!;const themeMode=useUIStore(value=>value.themeMode);
 const resources=useMemo(()=>createWorkspaceResourceExtension({applicationKey:launch.applicationKey,instanceId:entry.instanceId,installId:launch.binding.installId,revision:launch.revision,executionScope:launch.binding.executionScope,origin:launch.binding.origin,moduleId:launch.module.id,signal:entry.signal,onResourceChange:setResourceId}),[launch,entry]);
 useEffect(()=>()=>{queueMicrotask(()=>void resources.dispose());},[resources]);
 useEffect(()=>{void resources.setActive(entry.status!=='suspended');},[resources,entry.status]);
 const activity=useMemo(()=>({applicationKey:launch.applicationKey,instanceId:entry.instanceId,moduleId:launch.module.id,binding:{...launch.binding,revision:launch.revision}}),[launch,entry]);
 const seen=useRef(new Set<string>());
 const navigation=useMemo<WorkspaceExtension>(()=>({capabilities:['workspace.navigate'],handlers:{'workspace.navigate':(params,signal)=>{
  if(signal.aborted||entry.signal.aborted)throw new Error('cancelled');
  if(entry.status==='suspended')throw new Error('instance_inactive');
  if(!params||typeof params!=='object'||Array.isArray(params))throw new Error('invalid_navigation');
  const value=params as {path?:unknown;requestId?:unknown;replace?:unknown};const path=ownApplicationPath(value.path);
  if(typeof value.requestId!=='string'||!/^[a-zA-Z0-9:_-]{1,64}$/.test(value.requestId)||(value.replace!==undefined&&typeof value.replace!=='boolean'))throw new Error('invalid_navigation');
  if(seen.current.has(value.requestId)||value.requestId===route.requestId)return route;
  seen.current.add(value.requestId);if(seen.current.size>128)seen.current.delete(seen.current.values().next().value!);
  openWorkspaceApplication(item.applicationKey,path,value.replace===true,value.requestId);return {path,requestId:value.requestId};
 }}}),[entry,item.applicationKey,route]);
 const title=applicationText(item.declaration.title)+' · '+t(sourceLabel(launch.binding.origin));
 return <section aria-label={title} className="jx-workspaceFrame">
  <ActivityWorkspace context={activity} declared={[...(item.declaration.permissions??[])]} resourceId={resourceId} render={(activityExtension,controls)=><>
   {/* Only the visible instance owns the strip above the card; retained ones keep running without a header. */}
   {active&&<FrameTop>
    <WorkspaceRouteHeader active hostNavigation={hostNavigation} title={title} path={route.path}
     views={(item.declaration.views??[]).map(view=>({...view,title:applicationText(view.title)}))}
     label={t('应用二级导航')} onNavigate={path=>openWorkspaceApplication(item.applicationKey,path)}/>
    {controls}
    <IconButton label={t('关闭')} icon={<X/>} onClick={()=>void actions.close().then(ok=>{if(ok)navigateTo(pathForPanel('app_center'));})}/>
   </FrameTop>}
   <PluginWorkspaceFrame
  launch={launch} instanceId={entry.instanceId} signal={entry.signal} ownerScope={ownerScope} route={route} onReady={actions.ready} onLoading={actions.loading} onFailed={actions.failed} onRetry={actions.retry}
   theme={themeMode==='dark'||(themeMode==='system'&&systemPrefersDark())?'dark':'light'} locale={getLang()}
   extension={combineExtensions(state,navigation,...(launch.module.resource?[resources.extension]:[]),activityExtension)} /></>} />
 </section>;
}

function ActivityWorkspace({context, declared, resourceId, render}: {
  context: ActivityContext; declared: string[]; resourceId?: string;
  render: (extension: ReturnType<typeof createActivityExtension>, controls: ReactNode) => ReactNode;
}) {
  const extension = useMemo(() => createActivityExtension(context), [context]);
  const permissions = activityPermissions(declared);
  const grants = useActivityGrants(context, permissions.length > 0);
  return <>{render(extension, permissions.length > 0 && <ActivityControls permissions={permissions} grants={grants} resourceId={resourceId} />)}</>;
}

interface HeaderView {id:string;path:string;title:string}
interface Props {
 active:boolean;hostNavigation:boolean;title:string;path:string;views:readonly HeaderView[];
 label:string;onNavigate:(path:string)=>void;
}
let titleOwner:{token:symbol;previous:string;assigned:string}|undefined;
/** Host-owned route chrome. Plugin navigation updates labels without stealing frame focus. */
function WorkspaceRouteHeader({active,hostNavigation,title,path,views,label,onNavigate}:Props){
 const heading=useRef<HTMLHeadingElement>(null);
 const lastLocation=useRef<string|undefined>(undefined);
 const view=selectedWorkspaceView(views,path);
 const caption=view?view.title+' · '+title:title;
 const pathname=path.split(/[?#]/)[0];
 useEffect(()=>{
  if(!active)return;
  const token=Symbol('workspace-title');
  const previous=titleOwner?.previous??document.title;
  titleOwner={token,previous,assigned:caption};document.title=caption;
  return ()=>{
   if(titleOwner?.token!==token)return;
   if(document.title===titleOwner.assigned)document.title=titleOwner.previous;
   titleOwner=undefined;
  };
 },[active,caption]);
 useEffect(()=>{
  if(!active){lastLocation.current=undefined;return;}
  const changed=lastLocation.current!==pathname;
  lastLocation.current=pathname;
  if(!changed || !hostNavigation)return;
  const target=heading.current,current=document.activeElement;
  // A retained document can be typing while a route/catalog response arrives.
  // Only host controls or the document body yield focus to the route heading.
  if(!target || (current && current!==document.body && current!==target
   && !current.closest('button,a,[role="button"]')))return;
  target.focus({preventScroll:true});
 },[active,pathname,hostNavigation]);
 return <div className="jx-workspaceHeader">
  <h1 ref={heading} tabIndex={-1} className="jx-workspaceHeader-title">{caption}</h1>
  {!!views.length&&<nav aria-label={label} className="jx-workspaceHeader-views">{views.map(value=><HostButton key={value.id}
   tone="text" size="small" className="jx-workspaceHeader-view" aria-current={view?.id===value.id?'page':undefined}
   onClick={()=>onNavigate('/'+value.path.replace(/^\/+/,'') )}>{value.title}</HostButton>)}</nav>}
 </div>;
}

type WorkspaceView = NonNullable<ApplicationDeclaration['views']>[number];
/** One URL match drives both module selection and the host's secondary navigation. */
function selectedWorkspaceView<T extends Pick<WorkspaceView,'path'>>(views:readonly T[],path:string):T|undefined {
 const pathname=path.split(/[?#]/)[0];
 return [...views].sort((a,b)=>b.path.length-a.path.length).find(view=>{
  const prefix='/'+view.path.replace(/^\/+|\/+$/g,'');
  return pathname===prefix || (prefix!=='/' && pathname.startsWith(prefix+'/'));
 });
}

function createWorkspaceResourceExtension(binding: ResourceBinding) {
  const headers = { 'x-workbench-origin': binding.origin.id };
  const request: ResourceRequest = async <T,>(path: string, init: RequestInit) =>
    (await workbenchRequest<{ data: T }>(path, { ...init, headers: { ...init.headers, ...headers } }, binding.executionScope)).data;
  return createResourceExtension({
    ...binding,
    backgroundResources: async (signal) =>
      (await workbenchRequest<{ data: { background: { resourceId: string; applicationKey: string; instanceId: string }[] } }>('/v1/workbench/me/activity', { signal, headers }, binding.executionScope))
        .data.background.filter((v) => v.applicationKey === binding.applicationKey && v.instanceId === binding.instanceId).map((v) => v.resourceId),
  }, request);
}

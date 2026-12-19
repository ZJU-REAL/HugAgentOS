import {useEffect,useMemo,useRef,useState} from 'react';
import type {ModuleContribution} from '../plugin-ui/types';
import {attachWorkspaceBridge,type WorkspaceInfo,type WorkspaceExtension,type WorkspaceRoute} from './workspaceBridge';
import {t} from '../i18n';
import {identityKey,registerWorkbenchSession} from './invalidation';
import {createCapabilityHost} from './capabilityHost';
import { useCallback } from 'react';
import { Modal } from 'antd';
import { Check, FileText } from 'lucide-react';
import { List, Row } from '../components/ui';
import { HostButton } from './ui';
import type { HostConfirm, HostPrompt } from './capabilityHost';
import {combineExtensions} from './combineExtensions';
import { createHostPlatform } from './platformHost';
import { createPlatformExtension } from './platformExtension';
import { usePlatformConfirmation } from './usePlatformConfirmation';
import {useRevisionLease} from './useRevisionLease';
import {DiagnosticFailure} from './DiagnosticFailure';
import {HostNotice} from './ui';
import './workspace.css';
import {applicationText} from './externalApi';
import {packageAssetPath,sourceLabel,type WorkbenchOrigin,type WorkbenchSource} from './sourceIdentity';
import { API_BASE } from '../utils/apiBase';
import { PROTOCOL_VERSION } from '../constants/workbench';
export interface WorkspaceLaunch {
 applicationKey:string;revision:string;target:{kind:'plugin';moduleId:string};
 binding:{installId:string;packageRevision:string;slug:string;origin:WorkbenchOrigin;executionScope:WorkbenchSource};
 module:ModuleContribution;assetPath:string;context:WorkspaceInfo['context'];
}
export function PluginWorkspaceFrame({launch,theme,locale,onRetry,extension,onReady,onFailed,onLoading,route,ownerScope,signal,instanceId}:{
 launch:WorkspaceLaunch;theme:'light'|'dark';locale:string;onRetry:()=>void;extension?:WorkspaceExtension;
 instanceId:string;ownerScope?:string;signal?:AbortSignal;route?:WorkspaceRoute;onReady?:()=>void;onLoading?:()=>void;onFailed?:(code:string)=>void;
}){
 const frame=useRef<HTMLIFrameElement>(null);
 const {confirm,dialog}=useWorkspaceConfirmation();
 const host=useMemo(()=>createCapabilityHost(launch,confirm),[launch,confirm]);
 const platform=usePlatformExtension(host.authorize);
 host.attachPlatform(platform.adapter,platform.approve);
 const combined=useMemo<WorkspaceExtension>(()=>{
  const merged=combineExtensions(host,platform.extension,extension??{});
  return workspaceCapabilities(merged,launch.module.grants??[],extension);
 },[host,platform.extension,extension,launch.module.grants]);
 const [status,setStatus]=useState<'loading'|'ready'|'failed'>('loading');
 const [failureCode,setFailureCode]=useState<'bridge_timeout'|'page_failed'>('page_failed');
 const bridge=useRef<ReturnType<typeof attachWorkspaceBridge>|null>(null);
 const current=useRef({onReady,onFailed,onLoading});
 useEffect(()=>{current.current={onReady,onFailed,onLoading};},[onReady,onFailed,onLoading]);
 const lease=useRevisionLease(launch,()=>{
  bridge.current?.dispose();bridge.current=null;frame.current?.setAttribute('src','about:blank');
  setStatus('failed');current.current.onFailed?.('permission_denied');
 },instanceId);
 const {canInvoke}=lease;
 const guarded=useMemo<WorkspaceExtension>(()=>({...combined,
  handlers:Object.fromEntries(Object.entries(combined.handlers??{}).map(([method,handler])=>[
   method,(params:unknown,signal:AbortSignal)=>{
    if(!canInvoke())throw new Error('connection_recovering');
    return handler(params,signal);
   },
  ])),
 }),[combined,canInvoke]);
 const info=useMemo<WorkspaceInfo>(()=>({protocolVersion:PROTOCOL_VERSION,theme,locale,
  capabilities:['applications','workspace','host.info',...(combined.capabilities??[])],context:launch.context,route}),[theme,locale,launch,combined,route]);
 const initial=useRef(info),currentExtension=useRef(guarded);
 const identity=useRef(ownerScope||identityKey());
 useEffect(()=>{initial.current=info;currentExtension.current=guarded;},[info,guarded]);
 useEffect(()=>{
  if(!frame.current||!lease.ready)return;
  let ended=false;
  let timer:ReturnType<typeof setTimeout>|undefined;
  const documentFrame=frame.current;
  const clearTimer=()=>{if(timer!==undefined){clearTimeout(timer);timer=undefined;}};
  const fail=(code='bridge_timeout')=>{
   if(ended)return;ended=true;setFailureCode(code==='bridge_timeout'?'bridge_timeout':'page_failed');
   clearTimer();bridge.current?.dispose();bridge.current=null;setStatus('failed');current.current.onFailed?.(code);
  };
  const attached=attachWorkspaceBridge(documentFrame,initial.current,
   ()=>{if(!ended){clearTimer();setStatus('ready');current.current.onReady?.();}},fail,currentExtension.current);
  bridge.current=attached;
  // Each new document must handshake. A ready document cannot clear the next one's timeout.
  const documentLoaded=()=>{
   if(ended)return;
   clearTimer();setStatus('loading');current.current.onLoading?.();timer=setTimeout(fail,8000);
  };
  documentFrame.addEventListener('load',documentLoaded);
  documentLoaded();
  const revoke=()=>{ended=true;clearTimer();attached.dispose();bridge.current=null;documentFrame.setAttribute('src','about:blank');setStatus('failed');};
  const unregister=registerWorkbenchSession({identity:identity.current,applicationKey:launch.applicationKey,revision:launch.revision,revoke});
  signal?.addEventListener('abort',revoke,{once:true});if(signal?.aborted)revoke();
  return ()=>{documentFrame.removeEventListener('load',documentLoaded);unregister();signal?.removeEventListener('abort',revoke);ended=true;clearTimer();attached.dispose();bridge.current=null;};
 },[launch,host,signal,lease.ready]);
 useEffect(()=>bridge.current?.updateExtension(guarded),[guarded]);
 useEffect(()=>bridge.current?.update(info),[info]);
 useEffect(()=>{if(lease.status==='recovering')bridge.current?.suspend();},[lease.status]);
 const src=API_BASE+packageAssetPath(launch.assetPath,launch.applicationKey)+'&instanceId='+encodeURIComponent(instanceId);
 if(status==='failed')return <DiagnosticFailure applicationKey={launch.applicationKey} code={failureCode} onRetry={onRetry}/>;
 return <section aria-label={t('插件工作区')} className="jx-workspacePlugin">
  {dialog}{platform.dialog}
  {lease.status==='recovering'&&<HostNotice tone="warning">{t('连接中断，正在恢复。应用操作已暂停。')}</HostNotice>}
  {status==='loading'&&<div className="jx-workspacePlugin-loading"><HostNotice tone="loading" placement="page">{t('正在加载插件模块…')}</HostNotice></div>}
  {lease.ready&&<iframe ref={frame} src={src} title={applicationText(launch.module.title)+' · '+t(sourceLabel(launch.binding.origin))}
   sandbox="allow-scripts" referrerPolicy="no-referrer" className="jx-workspacePlugin-frame"/>}
 </section>;
}

interface Pending {prompt:HostPrompt;resolve:(id:string)=>void;reject:(error:Error)=>void;clear:()=>void}
const TITLES={approval:'批准插件能力',file:'选择供插件使用的文件',save:'保存插件文件',compose:'填写聊天草稿',navigate:'打开另一个应用'} as const;
function useWorkspaceConfirmation(){
 const [pending,setPending]=useState<Pending|null>(null);
 const [selection,setSelection]=useState('');
 const active=useRef<Pending|null>(null);
 const cancel=useCallback(()=>{const p=active.current;active.current=null;setPending(null);if(p){p.clear();p.reject(new Error('cancelled'));}},[]);
 useEffect(()=>cancel,[cancel]);
 const confirm:HostConfirm=useCallback((prompt,signal)=>new Promise<string>((resolve,reject)=>{
  if(signal.aborted){reject(new Error('cancelled'));return;}
  if(active.current){reject(new Error('confirmation_busy'));return;}
  const onAbort=()=>cancel();
  const value={prompt,resolve,reject,clear:()=>signal.removeEventListener('abort',onAbort)};
  signal.addEventListener('abort',onAbort,{once:true});active.current=value;setSelection('');setPending(value);
 }),[cancel]);
 const allow=(event:React.MouseEvent)=>{
  if(!event.nativeEvent.isTrusted)return;
  const p=active.current;if(!p)return;
  if(p.prompt.kind==='file'&&!selection)return;
  active.current=null;p.clear();setPending(null);p.resolve(selection);
 };
 const dialog=pending?<Modal open centered width={400} title={t(TITLES[pending.prompt.kind])} onCancel={cancel} footer={<>
  <HostButton tone="text" onClick={cancel}>{t('取消')}</HostButton>
  <HostButton tone="primary" onClick={allow} disabled={pending.prompt.kind==='file'&&!selection}>{t('允许')}</HostButton>
 </>}>
  <p>{pending.prompt.detail}</p>
  {pending.prompt.files&&<div role="listbox" aria-label={t('文件')}><List>{pending.prompt.files.map(file=><Row key={file.fileId} icon={<FileText/>}
   title={file.name} selected={selection===file.fileId} end={selection===file.fileId&&<Check/>} onClick={()=>setSelection(file.fileId)}/>)}</List></div>}
 </Modal>:null;
 return {confirm,dialog};
}

function usePlatformExtension(authorize:(method:string,signal:AbortSignal)=>Promise<void>){
 const adapter=useMemo(()=>createHostPlatform(),[]);
 const {approve,dialog}=usePlatformConfirmation();
 const extension=useMemo(()=>createPlatformExtension(adapter,{authorize,approve}),[adapter,authorize,approve]);
 useEffect(()=>()=>adapter.dispose(),[adapter]);
 return {adapter,extension,dialog,approve};
}

function workspaceCapabilities(merged:WorkspaceExtension,grants:readonly string[],
 hostExtension?:WorkspaceExtension):WorkspaceExtension {
 const declared=new Set(grants);
 // This method only changes the current app's URL. The trusted runtime owns
 // its namespace/binding checks; cross-app navigation remains a granted method.
 const ownNavigation=hostExtension?.capabilities?.includes('workspace.navigate')
  && typeof hostExtension.handlers?.['workspace.navigate']==='function';
 const capabilities=(merged.capabilities??[]).filter(capability=>capability==='workspace.navigate'
  ?ownNavigation
  :declared.has(capability)
   || (['resource.open','resource.lease','resource.close'].includes(capability)&&declared.has('resource.attach')));
 const handlers=Object.fromEntries(Object.entries(merged.handlers??{}).filter(([method])=>capabilities.includes(method)));
 return {...merged,capabilities,handlers};
}

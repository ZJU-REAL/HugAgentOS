import {validateMessage} from '@hugagent/workbench-protocol/message-bounds';
import { ApiResponseError } from '../utils/apiError';
import { WorkbenchSourceError } from './sourceRequest';
import { PROTOCOL_VERSION } from '../constants/workbench';
export interface WorkspaceRoute {path:string;requestId:string}
export interface WorkspaceInfo {
 route?:WorkspaceRoute;
 protocolVersion:string; theme:'light'|'dark'; locale:string; capabilities:string[];
 context:{applicationKey:string;installId:string;packageRevision:string;instanceId?:string;origin?:{kind:'local'|'cloud';id:string};executionScope?:'local'|'cloud'};
}
export type WorkspaceHandler=(params:unknown,signal:AbortSignal)=>unknown|Promise<unknown>;
export interface WorkspaceExtension {
 handlers?:Record<string,WorkspaceHandler>; capabilities?:string[];
 /** Revoke host-only approvals at every document/session boundary. */
 reset?:()=>void;
}
export function attachWorkspaceBridge(frame:HTMLIFrameElement,initial:WorkspaceInfo,
 ready:()=>void,failed:(code:string)=>void,extension:WorkspaceExtension={}) {
 let disposed=false,port:MessagePort|undefined,nonce='',clientNonce='',active=false;
 let generation=0,lastRequestId=0,info=initial,loaded=false;
 const times:number[]=[];
 const calls=new Map<string,AbortController>();
 let handlers=new Map(Object.entries(extension.handlers??{}));
 function reset(){
  generation++;active=false;port?.close();port=undefined;
  calls.forEach(c=>c.abort());calls.clear();extension.reset?.();
  nonce='';lastRequestId=0;times.length=0;
 }
 function initialize(){
  if(disposed || port || !loaded || !frame.contentWindow || !clientNonce)return;
  const currentGeneration=++generation;
  const channel=new MessageChannel(),currentPort=channel.port1;
  const currentNonce=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
  port=currentPort;nonce=currentNonce;
  const valid=()=>!disposed && generation===currentGeneration && port===currentPort;
  const post=(value:Record<string,unknown>)=>{
   if(!valid())return;
   try{const body={...value,nonce:currentNonce};validateMessage(body);currentPort.postMessage(body);}
   catch{currentPort.postMessage({type:'result',id:value.id,ok:false,code:'invalid_result',nonce:currentNonce});}
  };
  currentPort.onmessage=e=>{
   if(!valid())return;
   const m=e.data;
   try{validateMessage(m);}catch{failed('invalid_message');return;}
   if(!m || m.nonce!==currentNonce)return;
   if(m.type==='ready'){if(m.protocolVersion!==PROTOCOL_VERSION){failed('host_incompatible');return;}active=true;ready();return;}
   if(m.type==='failed'){failed('host_incompatible');return;}
   if(m.type==='dispose'){reset();return;}
   if(m.type==='cancel' && typeof m.id==='string'){calls.get(m.id)?.abort();return;}
   if(m.type!=='request'||!active||typeof m.id!=='string'||typeof m.method!=='string')return;
   const id=m.id,requestId=Number(id);
   if(!/^[1-9][0-9]{0,15}$/.test(id)||!Number.isSafeInteger(requestId)||requestId<=lastRequestId)return;
   lastRequestId=requestId;
   const now=Date.now();
   while(times.length && now-times[0]>=10000)times.shift();
   if(times.length>=30){post({type:'result',id,ok:false,code:'rate_limited'});return;}
   times.push(now);
   if(calls.size>=8){post({type:'result',id,ok:false,code:'concurrency_limit'});return;}
   if(['__proto__','prototype','constructor'].includes(m.method)){post({type:'result',id,ok:false,code:'unknown_method'});return;}
   const handler=m.method==='host.info'?()=>info:handlers.get(m.method);
   if(!handler){post({type:'result',id,ok:false,code:'unknown_method'});return;}
   const controller=new AbortController();calls.set(id,controller);
   let completed=false;
   const settle=(value:Record<string,unknown>)=>{
    if(completed)return;completed=true;clearTimeout(timer);
    controller.signal.removeEventListener('abort',cancelled);
    if(valid()){calls.delete(id);post({type:'result',id,...value});}
   };
   const cancelled=()=>settle({ok:false,code:'cancelled'});
   const timer=setTimeout(()=>{settle({ok:false,code:'bridge_timeout'});controller.abort();},10000);
   controller.signal.addEventListener('abort',cancelled,{once:true});
   Promise.resolve().then(()=>{if(controller.signal.aborted)throw new Error('cancelled');return handler(m.params??{},controller.signal);})
    .then(data=>settle({ok:true,data}),error=>settle({ok:false,code:workspaceErrorCode(error)}));
  };
  currentPort.start();
  frame.contentWindow.postMessage({type:'workbench:init',nonce:currentNonce,clientNonce,protocolVersion:PROTOCOL_VERSION,info},'*',[channel.port2]);
 }
 const hello=(e:MessageEvent)=>{
  if(disposed||e.source!==frame.contentWindow||e.origin!=='null'||e.data?.type!=='workbench:hello')return;
  try{validateMessage(e.data);}catch{return;}
  if(e.data.protocolVersion!==PROTOCOL_VERSION || typeof e.data.clientNonce!=='string'||!/^[0-9a-f]{32}$/.test(e.data.clientNonce)){failed('host_incompatible');return;}
  if(clientNonce!==e.data.clientNonce){reset();clientNonce=e.data.clientNonce;}
  loaded=true;initialize();
 };
 const load=()=>{reset();clientNonce='';loaded=true;};
 window.addEventListener('message',hello);frame.addEventListener('load',load);
 return {suspend(){calls.forEach(controller=>controller.abort());},update(next:WorkspaceInfo){validateMessage(next);info=next;if(active)port?.postMessage({type:'update',info,nonce});},
  /** Trusted host changes routes/handlers without replacing the document channel. */
  updateExtension(next:WorkspaceExtension){
   if(disposed)return;extension=next;handlers=new Map(Object.entries(next.handlers??{}));
  },
  dispose(){if(disposed)return;port?.postMessage({type:'closed',nonce});disposed=true;reset();
   window.removeEventListener('message',hello);frame.removeEventListener('load',load);}};
}

const HTTP_CODES=new Set([
 'activity_grant_quota_exhausted', 'activity_rate_limited', 'app_disabled', 'app_not_found',
 'app_view_not_found', 'application_exists', 'approval_invalid', 'audience_required',
 'auth_configuration_required', 'background_expired', 'background_not_found',
 'background_quota_exhausted', 'candidate_storage_quota_exceeded', 'capability_denied',
 'capability_limit', 'capability_not_declared', 'capability_not_granted',
 'capability_not_requested', 'capability_timeout', 'client_secret_required',
 'configuration_declaration_invalid', 'configuration_encryption_unavailable',
 'configuration_field_unknown', 'configuration_fields_conflict', 'configuration_not_declared',
 'configuration_session_required', 'configuration_too_large', 'configuration_values_required',
 'conflicting_policy', 'data_source_denied', 'data_source_not_found', 'diagnostic_not_found',
 'file_not_found', 'file_not_selected', 'file_selection_limit', 'file_size_invalid',
 'file_too_large', 'host_cookie_scope_overlap', 'host_incompatible', 'host_origin_required',
 'host_session_required', 'identity_provider_required', 'immutable_application_id',
 'installation_not_ready', 'instance_binding_mismatch', 'instance_closed', 'instance_expired',
 'instance_not_found', 'instance_quota_exceeded', 'instance_quota_exhausted', 'invalid_application',
 'invalid_auth_destination', 'invalid_auth_request', 'invalid_config_shape', 'invalid_declaration',
 'invalid_external_url', 'invalid_filename', 'invalid_instance_id', 'invalid_json',
 'invalid_launch_intent', 'invalid_launch_ticket', 'invalid_legacy_app_config',
 'invalid_legacy_navigation', 'invalid_list', 'invalid_login_challenge',
 'invalid_navigation_preferences', 'invalid_notification_content', 'invalid_origin',
 'invalid_policy_application', 'invalid_request', 'invalid_state', 'invalid_target_binding',
 'invalid_target_credentials', 'invalid_url', 'json_required', 'launch_failed',
 'launch_identity_mismatch', 'legacy_application_id', 'module_changed', 'module_not_declared',
 'module_unavailable', 'notification_quota_exhausted', 'origin_identity_invalid', 'origin_mismatch',
 'origin_unavailable', 'package_asset_invalid', 'package_asset_missing', 'package_css_not_bundled',
 'package_revision_invalid', 'package_script_not_bundled', 'page_too_large', 'permission_denied',
 'permission_revoked', 'plugin_upgrade_not_found', 'probe_busy', 'probe_failed',
 'probe_target_denied', 'request_too_complex', 'request_too_large', 'resource_binding_mismatch',
 'resource_module_mismatch', 'resource_owner_mismatch', 'response_too_large', 'revision_conflict',
 'revision_expired', 'session_revoked', 'state_contains_credentials', 'state_quota_exceeded',
 'state_reset_confirmation_required', 'state_reset_required', 'state_schema_mismatch',
 'unknown_or_duplicate_reference', 'unmapped_permission_preserved', 'unsupported_capability',
 'unsupported_external_field', 'unsupported_external_target', 'unsupported_policy_placement',
 'unsupported_reference_origin', 'upgrade_not_pending', 'user_not_found',
 'workbench_application_id',
]);
const SOURCE_CODES=new Set(['origin_mismatch','execution_plane_not_ready','source_not_supported','origin_unavailable']);
function workspaceErrorCode(error:unknown):string {
 if(error instanceof WorkbenchSourceError)return SOURCE_CODES.has(error.code)?error.code:'bridge_error';
 if(error instanceof ApiResponseError){
  const payload=error.payload;
  const detail=payload && typeof payload==='object' && !Array.isArray(payload)
   ? (payload as {detail?:unknown}).detail : undefined;
  const code=detail && typeof detail==='object' && !Array.isArray(detail)
   ? (detail as {code?:unknown}).code : undefined;
  return typeof code==='string' && HTTP_CODES.has(code)?code:'bridge_error';
 }
 return error instanceof Error && /^[a-z_]{1,64}$/.test(error.message)?error.message:'bridge_error';
}

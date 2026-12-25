import assert from 'node:assert/strict';
import {RevisionLease,type LeaseClock,type LeaseStatus,type LeaseReceipt} from '../src/workbench/revisionLease';
import {FakeClock} from './lib/ts-test-helpers';
import {ApiResponseError} from '../src/utils/apiError';

class Clock extends FakeClock implements LeaseClock {
 epoch=1_800_000_000_000;
 wall=()=>this.epoch+this.now;
 monotonic=()=>this.now;
 schedule=(action:()=>void,delay:number)=>this.set(action,delay) as unknown as ReturnType<typeof setTimeout>;
 cancel=this.clear;
}
function fixture(){
 const clock=new Clock(),statuses:LeaseStatus[]=[];
 let closes=0;
 const id='isolated-instance',revision='b'.repeat(64);
 const receipt=():LeaseReceipt=>({instanceId:id,revision,expiresAt:(clock.wall()+90000)/1000});
 let renew: (signal:AbortSignal)=>Promise<LeaseReceipt> = async()=>receipt();
 const requests:string[]=[];
 const lease=new RevisionLease({instanceId:id,revision,clock,
  request:async(method,signal)=>{requests.push(method);return method==='POST'?receipt():renew(signal);},
  close:async()=>{closes++;},changed:status=>statuses.push(status),
 });
 lease.start();
 return {clock,statuses,lease,receipt,requests,get closes(){return closes;},
  renew:(fn:typeof renew)=>{renew=fn;}};
}
{
 const f=fixture();await f.clock.flush();
 assert.equal(f.lease.canInvoke(),true);
 f.renew(async()=>{throw new TypeError('offline');});
 await f.clock.advance(30000);
 assert.equal(f.statuses.at(-1),'recovering');assert.equal(f.lease.canInvoke(),false);
 f.renew(async()=>f.receipt());await f.clock.advance(2000);
 assert.equal(f.statuses.at(-1),'ready');assert.equal(f.lease.canInvoke(),true);
 f.lease.dispose();assert.equal(f.closes,1);assert.equal(f.clock.pending,0);
}
for(const status of [401,403,410]){
 const f=fixture();await f.clock.flush();
 f.renew(async()=>{throw new ApiResponseError('denied',status,{});});
 await f.clock.advance(30000);
 assert.equal(f.statuses.at(-1),'revoked');assert.equal(f.lease.canInvoke(),false);
 const calls=f.requests.length;await f.clock.advance(100000);
 assert.equal(f.requests.length,calls);
}
{
 const f=fixture();await f.clock.flush();
 f.renew(async()=>{throw new ApiResponseError('temporary',503,{});});
 await f.clock.advance(90000);
 assert.equal(f.statuses.at(-1),'expired');assert.equal(f.lease.canInvoke(),false);
 assert.equal(f.clock.pending,0);
}
{
 const f=fixture();await f.clock.flush();
 let finish!:(receipt:LeaseReceipt)=>void;
 f.renew(()=>new Promise(resolve=>{finish=resolve;}));
 await f.clock.advance(40000);
 assert.equal(f.statuses.at(-1),'recovering','hung requests are bounded');
 f.lease.dispose();finish(f.receipt());await f.clock.flush();
 assert.equal(f.statuses.at(-1),'closed','late response cannot revive disposed lease');
}
{
 const f=fixture();await f.clock.flush();
 f.renew(async()=>{throw new TypeError('offline');});
 f.clock.epoch-=3600000;
 await f.clock.advance(90000);
 assert.equal(f.statuses.at(-1),'expired','wall rollback cannot extend a confirmed lease');
}
{
 const f=fixture();await f.clock.flush();
 f.clock.epoch+=120000;
 assert.equal(f.lease.canInvoke(),false,'call-time check rejects before delayed timers run');
 assert.equal(f.statuses.at(-1),'expired');
}
{
 const f=fixture();await f.clock.flush();
 f.renew(async()=>({...f.receipt(),instanceId:'other-instance'}));
 await f.clock.advance(30000);
 assert.equal(f.statuses.at(-1),'revoked','receipt must match exact instance');
}
console.log('Revision lease: recovery, terminal authorization, expiry, request timeout, late replies, clock changes and receipt binding passed');

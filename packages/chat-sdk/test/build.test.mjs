import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync,mkdtempSync,cpSync,symlinkSync,existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
const root=fileURLToPath(new URL('../../../',import.meta.url));
test('frontend build entry compiles the SDK without SDK-local node_modules',()=>{
 mkdirSync(path.join(root,'.scratch'),{recursive:true});
 const clean=mkdtempSync(path.join(root,'.scratch/chat-sdk-clean-'));
 for(const file of ['packages/chat-sdk/src','packages/chat-sdk/tsconfig.json','packages/chat-sdk/package.json',
  'scripts/build-chat-sdk.mjs','src/frontend/package.json'])
  cpSync(path.join(root,file),path.join(clean,file),{recursive:true});
 symlinkSync(path.join(root,'src/frontend/node_modules'),path.join(clean,'src/frontend/node_modules'),'dir');
 execFileSync(process.execPath,[path.join(clean,'scripts/build-chat-sdk.mjs')],{cwd:clean,stdio:'pipe'});
 assert.equal(existsSync(path.join(clean,'packages/chat-sdk/node_modules')),false);
 assert.equal(existsSync(path.join(clean,'packages/chat-sdk/dist/react.js')),true);
});

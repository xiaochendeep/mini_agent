#!/usr/bin/env node
// Deploy from the checked-out, tested revision. Does not touch existing PVCs or Services.
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {randomBytes} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';
const tag=process.argv[2];
if(!tag||!/^[a-zA-Z0-9_.-]+$/.test(tag))throw Error('Usage: node deploy/sandbox/local.mjs <immutable-image-tag>');
const ctx=['--context','kind-mini-agent'];
function run(bin,args,input,quiet=false){return execFileSync(bin,args,{input,encoding:'utf8',stdio:quiet?['pipe','pipe','pipe']:['pipe','inherit','inherit'],timeout:600000});}
function k(args,input,quiet=false){return run('kubectl',[...ctx,...args],input,quiet);}
function apply(obj){k(['apply','-f','-'],typeof obj==='string'?obj:JSON.stringify(obj));}
const images={app:'mini-agent:'+tag,manager:'mini-agent-manager:'+tag,runtime:'mini-agent-sandbox:'+tag};
for(const [image,file] of [[images.app,'Dockerfile'],[images.manager,'deploy/sandbox/manager.Dockerfile'],[images.runtime,'deploy/sandbox/runtime.Dockerfile']]){
 run('docker',['--context','colima-mini-agent','build','-f',file,'-t',image,'.']);
}
execFileSync('kind',['load','docker-image',...Object.values(images),'--name','mini-agent'],{env:{...process.env,DOCKER_CONTEXT:'colima-mini-agent'},stdio:'inherit',timeout:180000});
apply(readFileSync('deploy/sandbox/network-policy.yaml','utf8'));
k(['-n','kube-system','rollout','status','daemonset/kube-network-policies','--timeout=120s']);
run('docker',['--context','colima-mini-agent','exec','mini-agent-control-plane','mkdir','-p','/var/lib/kubelet/seccomp']);
run('docker',['--context','colima-mini-agent','exec','-i','mini-agent-control-plane','sh','-c','cat > /var/lib/kubelet/seccomp/mini-agent-offline.json'],readFileSync('deploy/sandbox/offline-seccomp.json'));
const old=k(['-n','mini-agent','get','secret','sandbox-identities','--ignore-not-found','-o','json'],undefined,true);
const tokens=old.trim()?JSON.parse(Buffer.from(JSON.parse(old).data['tokens.json'],'base64')):Object.fromEntries(['main','codex','antigravity','hermes','deepseekharness','cursor'].map(n=>[n,randomBytes(32).toString('hex')]));
for(const lane of ['main','codex','antigravity','hermes','deepseekharness','cursor']) tokens[lane]??=randomBytes(32).toString('hex');
apply({apiVersion:'v1',kind:'Secret',metadata:{name:'sandbox-identities',namespace:'mini-agent'},stringData:{'tokens.json':JSON.stringify(tokens)}});
for(const [lane,token] of Object.entries(tokens))apply({apiVersion:'v1',kind:'Secret',metadata:{name:'execution-identity-'+lane,namespace:'mini-agent'},stringData:{token}});
apply(readFileSync('deploy/sandbox/resources.yaml','utf8').replace('MANAGER_IMAGE',images.manager).replace('RUNTIME_IMAGE',images.runtime));
k(['-n','mini-agent','rollout','status','deployment/sandbox-manager','--timeout=120s']);
try{
 let ready=false;
 for(let i=0;i<120;i++){
  const pods=JSON.parse(k(['-n','mini-agent-sandbox','get','pods','-l','app=mini-agent-sandbox','-o','json'],undefined,true)).items;
  if(pods.filter(p=>!p.metadata.deletionTimestamp&&p.status.conditions?.some(c=>c.type==='Ready'&&c.status==='True')).length===2){ready=true;break;}
  await delay(1000);
 }
 if(!ready)throw Error('Two warm sandboxes did not become ready');
 run(process.execPath,['deploy/sandbox/verify-isolation.mjs']);
 k(['-n','mini-agent','set','env','deployment/sandbox-manager','SANDBOX_VERIFIED=true']);
 k(['-n','mini-agent','rollout','status','deployment/sandbox-manager','--timeout=120s']);
 k(['-n','mini-agent','exec','-i','deployment/sandbox-manager','--','python','-'],readFileSync('deploy/sandbox/verify-pool.py'));
}catch(error){
 k(['-n','mini-agent','set','env','deployment/sandbox-manager','SANDBOX_VERIFIED=false']);
 throw error;
}
k(['-n','mini-agent','patch','deployment','main','--type=strategic','-p',JSON.stringify({spec:{template:{spec:{containers:[{name:'app',image:images.app,env:[{name:'MINI_AGENT_EXECUTION_URL',value:'http://sandbox-manager:8080'},{name:'MINI_AGENT_EXECUTION_TOKEN',valueFrom:{secretKeyRef:{name:'execution-identity-main',key:'token'}}}]}]}}}})]);
k(['-n','mini-agent','annotate','deployment/main','mini-agent/commit='+tag,'mini-agent/source=remote','--overwrite']);
k(['-n','mini-agent','rollout','status','deployment/main','--timeout=120s']);
const result=await fetch('http://127.0.0.1:8784/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider_mode:'responses',base_url:'http://host.lima.internal:3425/v1',model:'codex/gpt-6-luna',reasoning_effort:'low',max_output_tokens:2048,max_steps:6,enable_subagent:false,allow_code_exec:true})});
if(!result.ok)throw Error('Application model configuration failed: '+result.status);
console.log('Deployed main, preserved PVCs/ports; Luna low/2048/6, two warm sandboxes verified.');

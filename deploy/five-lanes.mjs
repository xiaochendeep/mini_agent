// One-time, resumable migration. Back up application PVCs before running.
// Keeps original PVC names/UIDs and main unchanged. No cluster recreation.
import {execFileSync as exec} from 'node:child_process';
import {randomBytes} from 'node:crypto';
const lanes=[['codex','lane-1',30081],['antigravity','lane-2',30082],['hermes','lane-3',30083],['deepseekharness',null,30085],['cursor',null,30086]];
const k=(args,input)=>exec('kubectl',['--context','kind-mini-agent','-n','mini-agent',...args],{input,encoding:'utf8',maxBuffer:32*1024*1024});
const get=(kind,name)=>JSON.parse(k(['get',kind,name,'-o','json']));
const exists=(kind,name)=>!!k(['get',kind,name,'--ignore-not-found','-o','name']).trim();
const apply=obj=>k(['apply','-f','-'],JSON.stringify(obj));
const base=get('deployment','main');
// Stop before mutations if an application task is active; never interrupt user work.
const idle=`import sqlite3,pathlib,sys
p=pathlib.Path('/data/sessions/sessions.sqlite3')
if p.exists():
 c=sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True)
 if c.execute("SELECT count(*) FROM tasks WHERE ended_at IS NULL").fetchone()[0]:sys.exit('Active tasks: migration must wait')`;
for(const name of ['main',...lanes.map(x=>exists('deployment',x[0])?x[0]:x[1]||x[0])]){
 if(exists('deployment',name))k(['exec','deployment/'+name,'--','python','-c',idle]);
}
const secret=get('secret','sandbox-identities');
const tokens=JSON.parse(Buffer.from(secret.data['tokens.json'],'base64'));
for(const [name] of lanes)tokens[name]??=randomBytes(32).toString('hex');
// Retain old identities so historical checkpoints remain addressable.
apply({apiVersion:'v1',kind:'Secret',metadata:{name:'sandbox-identities',namespace:'mini-agent'},stringData:{'tokens.json':JSON.stringify(tokens)}});
for(const [name] of lanes)apply({apiVersion:'v1',kind:'Secret',metadata:{name:'execution-identity-'+name,namespace:'mini-agent'},stringData:{token:tokens[name]}});
for(const [name,old,port] of lanes){
 const claim=old?'data-'+old:'data-'+name;
 if(old&&!exists('pvc',claim))throw Error('Missing preserved PVC '+claim);
 if(!old)apply({apiVersion:'v1',kind:'PersistentVolumeClaim',metadata:{name:claim,namespace:'mini-agent'},spec:{accessModes:['ReadWriteOnce'],resources:{requests:{storage:'1Gi'}}}});
 if(old&&exists('deployment',old)){
   k(['scale','deployment/'+old,'--replicas=0']);
   k(['wait','--for=delete','pod','-l','app=mini-agent,lane='+old,'--timeout=120s']);
 }
 const labels={app:'mini-agent',lane:name};
 const spec=structuredClone(base.spec);spec.selector={matchLabels:labels};spec.template.metadata={labels};spec.replicas=1;
 spec.template.spec.volumes.find(v=>v.name==='data').persistentVolumeClaim.claimName=claim;
 const app=spec.template.spec.containers.find(c=>c.name==='app');
 app.env=(app.env||[]).filter(e=>!['MINI_AGENT_EXECUTION_TOKEN','MINI_AGENT_EXECUTION_URL'].includes(e.name));
 app.env.push({name:'MINI_AGENT_EXECUTION_URL',value:'http://sandbox-manager:8080'},{name:'MINI_AGENT_EXECUTION_TOKEN',valueFrom:{secretKeyRef:{name:'execution-identity-'+name,key:'token'}}});
 apply({apiVersion:'apps/v1',kind:'Deployment',metadata:{name,namespace:'mini-agent',annotations:{'mini-agent/branch':name,'mini-agent/migrated-from':old||'new','mini-agent/commit':base.metadata.annotations?.['mini-agent.openai.local/commit']||'see-image'}},spec});
 k(['rollout','status','deployment/'+name,'--timeout=180s']);
 if(old&&exists('service',old))k(['delete','service',old]);
 apply({apiVersion:'v1',kind:'Service',metadata:{name,namespace:'mini-agent'},spec:{type:'NodePort',selector:labels,ports:[{port:8765,targetPort:'http',nodePort:port}]}});
 if(old&&exists('deployment',old))k(['delete','deployment',old]);
 k(['label','pvc',claim,'mini-agent-lane='+name,'--overwrite']);
 console.log(name+': Ready; preserved/mounted '+claim+'; NodePort '+port);
}

import {execFileSync} from 'node:child_process';
const ctx=['--context','kind-mini-agent'];
function k(args,input){return execFileSync('kubectl',[...ctx,...args],{input,encoding:'utf8',timeout:60000});}
const pods=JSON.parse(k(['-n','mini-agent-sandbox','get','pods','-l','app=mini-agent-sandbox','-o','json'])).items;
if(pods.length<2)throw Error('Two warm pods required');
const script=`import socket,os,pathlib,json
for family in [socket.AF_INET,socket.AF_INET6,socket.AF_PACKET]:
 try:
  socket.socket(family);raise AssertionError('IP socket allowed')
 except PermissionError:pass
assert os.getuid()==1000
assert not pathlib.Path('/var/run/secrets/kubernetes.io/serviceaccount/token').exists()
try:
 pathlib.Path('/root-check').write_text('bad');raise AssertionError('Writable root')
except OSError:pass
assert not any(k in os.environ for k in ['OPENAI_API_KEY','GITHUB_TOKEN','MAGPIE_API_KEY'])
print('seccomp IPv4/IPv6/raw sockets, UID, root filesystem, token isolation: PASS')
`;
console.log(k(['-n','mini-agent-sandbox','exec','-i',pods[0].metadata.name,'--','python','-'],script).trim());
// A trusted probe with RuntimeDefault (not offline seccomp) independently tests NetworkPolicy.
const name='network-policy-probe-'+Date.now();
const template={apiVersion:'v1',kind:'Pod',metadata:{name,namespace:'mini-agent-sandbox',labels:{app:'isolation-probe'}},spec:{restartPolicy:'Never',automountServiceAccountToken:false,securityContext:{runAsNonRoot:true,runAsUser:1000,runAsGroup:1000,seccompProfile:{type:'RuntimeDefault'}},containers:[{name:'probe',image:pods[0].spec.containers[0].image,imagePullPolicy:'Never',command:['sleep','120'],securityContext:{allowPrivilegeEscalation:false,readOnlyRootFilesystem:true,capabilities:{drop:['ALL']}},resources:{requests:{cpu:'10m',memory:'32Mi'},limits:{cpu:'100m',memory:'128Mi'}}}]}};
const main=JSON.parse(k(['-n','mini-agent','get','pod','-l','app=mini-agent,lane=main','-o','json'])).items;
const service=JSON.parse(k(['-n','mini-agent','get','service','sandbox-manager','-o','json']));
const host=service.spec.clusterIP;
try{
 k(['apply','-f','-'],JSON.stringify(template));k(['-n','mini-agent-sandbox','wait','--for=condition=Ready','pod/'+name,'--timeout=45s']);
 const code=`import socket,time\ntime.sleep(3)\ns=socket.socket();s.settimeout(2)\ntry:\n s.connect(('${host}',8080));raise AssertionError('NetworkPolicy bypass')\nexcept (TimeoutError,OSError) as e:\n print('NetworkPolicy independently blocked manager TCP:',type(e).__name__)\n`;
 console.log(k(['-n','mini-agent-sandbox','exec','-i',name,'--','python','-'],code).trim());
 // Positive control proves the target is listening.
 console.log(k(['-n','mini-agent','exec','deployment/sandbox-manager','--','python','-c',`import urllib.request;assert urllib.request.urlopen('http://${host}:8080/health',timeout=3).status==200;print('Network target positive control: PASS')`]).trim());
}finally{k(['-n','mini-agent-sandbox','delete','pod',name,'--ignore-not-found=true','--grace-period=0','--wait=true']);}

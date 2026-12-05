import {Bash, parse, getCommandNames} from 'just-bash';
import {stdin, stdout} from 'node:process';
const allowed = new Set('cat cp cut diff echo printf grep rg head tail sort uniq wc tr sed awk jq ls mkdir mv rm rmdir touch pwd cd basename dirname find stat du tee true false sleep seq date test ['.split(' '));
let raw=''; for await(const chunk of stdin){raw+=chunk; if(raw.length>100*1024*1024)throw Error('input limit');}
const request=JSON.parse(raw);
let reason='';
try {
  const ast=parse(request.command);
  function visit(n){
    if(!n||typeof n!=='object')return;
    if(n.type==='SimpleCommand'&&n.name){
      const parts=n.name.parts||[];
      const literal=parts.length===1&&['Literal','SingleQuoted'].includes(parts[0].type)?parts[0].value:null;
      if(!literal||!allowed.has(literal)) reason=`Command requires a real runtime: ${literal||'dynamic command'}`;
    }
    for(const v of Object.values(n))if(Array.isArray(v))v.forEach(visit);else visit(v);
  }
  visit(ast);
  if(/\bfind\b[\s\S]*-exec(?:dir)?\b/.test(request.command))reason='find -exec requires the real runtime';
} catch {reason='Syntax requires a real shell';}
if(reason){stdout.write(JSON.stringify({needs_sandbox:true,reason}));} else {
  const files=Object.fromEntries(Object.entries(request.files||{}).filter(([k])=>!k.endsWith('/')).map(([k,v])=>['/workspace/'+k,Buffer.from(v,'base64')]));
  const bash=new Bash({files,cwd:'/workspace'+(request.cwd&&request.cwd!=='.'?'/'+request.cwd:''),env:{HOME:'/workspace',PATH:'/usr/bin'},commands:getCommandNames().filter(x=>allowed.has(x)),python:false,javascript:false,
    executionLimits:{maxExecutionTimeMs:10000,maxCommandCount:1000,maxLoopIterations:1000,maxCallDepth:20,maxSourceBytes:65536,maxFileSystemBytes:67108864,maxLiveBytes:134217728,maxOutputSize:65536}});
  await bash.fs.mkdir('/workspace',{recursive:true});
  for(const k of Object.keys(request.files||{}))if(k.endsWith('/'))await bash.fs.mkdir('/workspace/'+k,{recursive:true});
  try {
    const result=await bash.exec(request.command);
    if(result.exitCode===127){stdout.write(JSON.stringify({needs_sandbox:true,reason:'Command needs an external program; virtual changes discarded'}));process.exit(0);}
    const out={};let size=0,count=0;
    async function walk(dir){const names=await bash.fs.readdir(dir);if(!names.length&&dir!=='/workspace')out[dir.slice('/workspace/'.length)+'/']='';for(const name of names){const path=dir+'/'+name;const stat=await bash.fs.lstat(path);if(stat.isSymbolicLink)throw Error('Symlink outputs cannot be persisted');if(stat.isDirectory)await walk(path);else{const b=await bash.fs.readFileBuffer(path);size+=b.length;if(size>67108864||++count>10000)throw Error('snapshot limit');out[path.slice('/workspace/'.length)]=Buffer.from(b).toString('base64');}}}
    await walk('/workspace');
    stdout.write(JSON.stringify({exit_code:result.exitCode,stdout:result.stdout.slice(0,65536),stderr:result.stderr.slice(0,65536),files:out,backend:'virtual'}));
  }catch(error){stdout.write(JSON.stringify({exit_code:1,stdout:'',stderr:String(error.message),files:request.files,backend:'virtual'}));}
}

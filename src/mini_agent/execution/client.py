"""Session working copies and compare-before-write promotion to imported projects."""
from __future__ import annotations
import asyncio
import base64
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import uuid
import httpx
from .files import snapshot,restore,validate,safe_name,fingerprint
from ..tools.files import atomic_write_text
from ..tools.base import tool


class SessionWorkspace:
    def __init__(self,base:Path,session_id:str,manager_url:str,token:str,delivery,run_id:str):
        self.directory=base/'workspaces'/session_id
        self.root=self.directory/'files'
        self.meta=self.directory/'state.json'
        self.journal=self.directory/'promotion.json'
        self.session_id=session_id;self.url=manager_url.rstrip('/');self.token=token
        self.delivery=delivery;self.run_id=run_id
        self.directory.mkdir(parents=True,exist_ok=True)
        self.root.mkdir(exist_ok=True)
        self.lock=asyncio.Lock()
        self.state=json.loads(self.meta.read_text()) if self.meta.exists() else {'version':0,'projects':{},'baseline':{},'initialized':False}
        self.recover_promotion()

    def save_state(self):atomic_write_text(self.meta,json.dumps(self.state))

    def seed(self,repos,uploads):
        files=snapshot(self.root) if self.state['initialized'] else {}
        projects=dict(self.state['projects'])
        desired={'repos/'+r.repo_id:str(Path(r.local_path).resolve()) for r in repos}
        for prefix in set(projects)-set(desired):
            if any(c['name'].startswith(prefix+'/') for c in self.changes()):
                raise ValueError('Apply or discard pending project changes before unmounting this repository')
            files={k:v for k,v in files.items() if not k.startswith(prefix+'/')}
            self.state['baseline']={k:v for k,v in self.state['baseline'].items() if not k.startswith(prefix+'/')}
            projects.pop(prefix)
        for prefix,root in desired.items():
            if prefix not in projects:
                for name,data in snapshot(Path(root)).items():
                    files[prefix+'/'+name]=data
                    self.state['baseline'][prefix+'/'+name]=data
            projects[prefix]=root
        for path,name in uploads:
            key='inputs/'+safe_name(name)
            if Path(path).is_file() and key not in files:
                files[key]=base64.b64encode(Path(path).read_bytes()).decode()
                self.state['baseline'][key]=files[key]
        validate(files);restore(self.root,files)
        self.state.update(initialized=True,projects=projects)
        self.save_state()

    async def request(self,method,path,**kwargs):
        if not self.url:raise RuntimeError('Execution manager is not configured; host execution is disabled')
        async with httpx.AsyncClient(timeout=300) as client:
            response=await client.request(method,self.url+path,headers={'Authorization':'Bearer '+self.token},**kwargs)
            if response.status_code>=400:
                raise RuntimeError(f'Execution service {response.status_code}: {response.text[:300]}')
            return response.json()

    async def status(self):return await self.request('GET',f'/sessions/{self.session_id}/status')

    async def execute(self,command,cwd='.',backend='auto',purpose='general',readonly=False):
        async with self.lock:
            files=snapshot(self.root)
            payload={'session_id':self.session_id,'operation_id':uuid.uuid4().hex,'command':command,'cwd':cwd,
                     'backend':backend,'purpose':purpose,'files':files,'version':self.state['version'],'readonly':readonly}
            try: result=await self.request('POST','/execute',json=payload)
            except asyncio.CancelledError:
                await asyncio.shield(self.request('POST',f'/sessions/{self.session_id}/cancel'))
                raise
            new=result.pop('files')
            validate(new)
            restore(self.root,new)
            self.state['version']=result['version'];self.save_state()
            result['changed_files']=[k for k in files.keys()|new.keys() if files.get(k)!=new.get(k)]
            result['references']=[]
            # Reads are recorded by explicit file tools, not inferred from shell text.
            return result

    def target(self,name):
        name=safe_name(name)
        p=(self.root/name).resolve()
        if not p.is_relative_to(self.root.resolve()):raise ValueError('Path outside session workspace')
        return p

    def tools(self,permissions):
        ws=self
        @tool(name='list_dir',description='List session workspace directories; imported projects are under repos/.',risk='read')
        async def list_dir(path:str='.'):
            p=ws.root if path=='.' else ws.target(path)
            return [{'name':x.name,'type':'dir' if x.is_dir() else 'file'} for x in sorted(p.iterdir())]
        @tool(name='read_file',description='Read a UTF-8 file from this session working copy.',risk='read')
        async def read_file(path:str):
            p=ws.target(path)
            return {'path':path,'content':p.read_text()[:100000], 'references':[{'kind':'workspace','title':path,'location':path}]}
        @tool(name='write_file',description='Write UTF-8 content in this session working copy. Successful tasks promote project changes.',risk='write')
        async def write_file(path:str,content:str):
            p=ws.target(path);p.parent.mkdir(parents=True,exist_ok=True);atomic_write_text(p,content)
            return {'path':path,'bytes_written':len(content.encode())}
        @tool(name='edit_file',description='Replace an exact string inside a session workspace file.',risk='write')
        async def edit_file(path:str,old_text:str,new_text:str):
            p=ws.target(path);text=p.read_text()
            if not old_text or text.count(old_text)!=1:raise ValueError('Expected one unique old_text match')
            atomic_write_text(p,text.replace(old_text,new_text));return {'path':path}
        @tool(name='execute_command',description='Execute a command. auto uses a virtual shell; real Python/Node/programs use an offline Kubernetes sandbox. Use purpose=test/build for actual tests/builds. cwd is relative to the session workspace.',risk='write',timeout=290)
        async def execute_command(command:str,cwd:str='.',backend:str='auto',purpose:str='general'):
            return await ws.execute(command,cwd,backend,purpose,permissions.file_access=='readonly')
        @tool(name='run_shell',description='Compatibility alias for execute_command; never runs in the main service.',risk='write',timeout=290)
        async def run_shell(command:str,cwd:str='.'):
            return await ws.execute(command,cwd,readonly=permissions.file_access=='readonly')
        result=[list_dir,read_file]
        if permissions.file_access!='readonly':result.extend([write_file,edit_file])
        if permissions.allow_code_exec:result.extend([execute_command,run_shell])
        for t in result:t.effect_scope="session"
        return result

    def changes(self):
        current=snapshot(self.root);baseline=self.state['baseline'];changes=[]
        for name in sorted(current.keys()|baseline.keys()):
            if name.endswith('/') or current.get(name)==baseline.get(name):continue
            prefix=next((x for x in self.state['projects'] if name.startswith(x+'/')),None)
            if prefix:
                rel=name[len(prefix)+1:];safe_name(rel)
                target=Path(self.state['projects'][prefix])/rel
                root=Path(self.state['projects'][prefix]).resolve()
                if not target.resolve().is_relative_to(root) or target.is_symlink():raise ValueError('Promotion path escaped project')
                changes.append({'name':name,'target':str(target),'root':str(root),'before':baseline.get(name),'after':current.get(name)})
        return changes

    def recover_promotion(self):
        if not self.journal.exists():return
        journal=json.loads(self.journal.read_text())
        if journal['state']=='applying':
            # Only restore files that still equal our intended write; preserve external edits.
            for c in journal['changes']:
                self._check_target(c)
                p=Path(c['target']);actual=base64.b64encode(p.read_bytes()).decode() if p.is_file() else None
                if actual==c['after']:self._write(p,c['before'])
        elif journal['state']=='committed':
            for c in journal['changes']:
                if c['after'] is None:self.state['baseline'].pop(c['name'],None)
                else:self.state['baseline'][c['name']]=c['after']
            self.save_state()
        self.journal.unlink()

    @staticmethod
    def _check_target(change):
        p=Path(change['target'])
        if p.is_symlink() or (change.get('root') and not p.resolve().is_relative_to(Path(change['root']))):
            raise ValueError('Project path changed while waiting for promotion')

    @staticmethod
    def _write(path,data):
        if data is None:
            path.unlink(missing_ok=True);return
        path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_name('.mini-agent-'+uuid.uuid4().hex)
        try:
            mode=path.stat().st_mode & 0o777 if path.is_file() else 0o644
            tmp.write_bytes(base64.b64decode(data));tmp.chmod(mode);os.replace(tmp,path)
        finally:tmp.unlink(missing_ok=True)

    def promote(self,changes):
        # A process-wide filesystem lock serializes overlapping project promotions.
        with (self.directory.parent/'.promotion.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            conflicts=[]
            for c in changes:
                self._check_target(c)
                p=Path(c['target']);actual=base64.b64encode(p.read_bytes()).decode() if p.is_file() else None
                if p.is_symlink() or actual!=c['before']:conflicts.append(c['name'])
            if conflicts:return {'status':'conflict','files':conflicts}
            atomic_write_text(self.journal,json.dumps({'state':'applying','changes':changes}))
            try:
                for c in changes:
                    self._check_target(c)
                    self._write(Path(c['target']),c['after'])
                atomic_write_text(self.journal,json.dumps({'state':'committed','changes':changes}))
                for c in changes:
                    if c['after'] is None:self.state['baseline'].pop(c['name'],None)
                    else:self.state['baseline'][c['name']]=c['after']
                self.save_state();self.journal.unlink()
            except BaseException:self.recover_promotion();raise
        return {'status':'applied','files':[c['name'] for c in changes]}

    async def checkpoint_files(self):
        async with self.lock:
            result=await self.request('PUT',f'/sessions/{self.session_id}/checkpoint',json={'version':self.state['version'],'files':snapshot(self.root)})
            self.state['version']=result['version'];self.save_state()

    async def reconnect(self):
        saved=await self.request('GET',f'/sessions/{self.session_id}/checkpoint')
        if saved['version']>self.state['version']:
            restore(self.root,saved['files']);self.state['version']=saved['version'];self.save_state()

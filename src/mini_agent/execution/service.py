"""Single-owner execution manager: atomic leases, durable checkpoints, no host shell."""
from __future__ import annotations
import asyncio
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from .files import validate, fingerprint, safe_name


class ExecuteRequest(BaseModel):
    session_id: str
    operation_id: str
    command: str = Field(max_length=65536)
    cwd: str = '.'
    backend: str = 'auto'
    purpose: str = 'general'
    readonly: bool = False
    files: dict[str,str] = Field(default_factory=dict)
    version: int = 0
    timeout: float = Field(default=60,ge=1,le=120)


class ExecutionManager:
    def __init__(self,root: Path,backend,worker: str,*,enabled=True,idle_seconds=600):
        self.root=root;root.mkdir(parents=True,exist_ok=True)
        self.backend,self.worker,self.enabled=backend,worker,enabled
        self.idle_seconds=idle_seconds
        self.lock=asyncio.Lock();self.session_locks={};self.operations={};self.sim_slots=asyncio.Semaphore(2)
        self.leases={};self.last_used={};self.warming=set();self.waiting=set();self.ticker=None
        self.owner=None
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS checkpoints(key TEXT PRIMARY KEY, version INTEGER NOT NULL, files TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS occupied(pod TEXT PRIMARY KEY, key TEXT NOT NULL)')

    def db(self): return sqlite3.connect(self.root/'execution.sqlite3',timeout=30)

    async def start(self):
        self.owner=(self.root/'.owner').open('a');fcntl.flock(self.owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with self.db() as db: old=db.execute('SELECT pod FROM occupied').fetchall()
        for (pod,) in old: await self.backend.delete(pod)
        with self.db() as db: db.execute('DELETE FROM occupied')
        self.ticker=asyncio.create_task(self.maintain())

    async def close(self):
        if self.ticker: self.ticker.cancel();await asyncio.gather(self.ticker,return_exceptions=True)
        for task in list(self.operations.values()): task.cancel()
        await asyncio.gather(*list(self.operations.values()),return_exceptions=True)
        if self.owner:self.owner.close()

    def checkpoint(self,key):
        with self.db() as db: row=db.execute('SELECT version,files FROM checkpoints WHERE key=?',(key,)).fetchone()
        return {'version':row[0],'files':json.loads(row[1])} if row else {'version':0,'files':{}}

    def save(self,key,version,files):
        validate(files)
        raw=json.dumps(files,separators=(',',':'))
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT version FROM checkpoints WHERE key=?',(key,)).fetchone()
            if (row[0] if row else 0)!=version: raise HTTPException(409,'Workspace version conflict')
            total=db.execute('SELECT COALESCE(SUM(length(files)),0) FROM checkpoints WHERE key!=?',(key,)).fetchone()[0]
            if total+len(raw)>10*1024**3: raise HTTPException(507,'Checkpoint storage quota reached')
            db.execute('INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)',(key,version+1,raw))
        return version+1

    async def maintain(self):
        while True:
            try:
                async with self.lock:
                    pods=await self.backend.list()
                    names={p['name'] for p in pods}
                    for key,pod in list(self.leases.items()):
                        if pod not in names or (time.monotonic()-self.last_used.get(key,0)>self.idle_seconds and key not in self.operations):
                            await self._release(key)
                    for pod in pods:
                        if pod.get('failed') or (not pod['ready'] and pod.get('age',0)>120) or (getattr(self.backend,'image',None) and pod.get('image')!=self.backend.image):
                            await self.backend.delete(pod['name'])
                            pod['deleting']=True
                    occupied=set(self.leases.values())
                    free=[p for p in pods if p['name'] not in occupied and not p['deleting']]
                    # Pending Pods count toward the target, preventing overprovision.
                    for _ in range(min(max(0,2-len(free)),max(0,4-len(pods)))):
                        await self.backend.create()
            except asyncio.CancelledError: raise
            except Exception as e: self.last_error=type(e).__name__+': '+str(e)[:250]
            await asyncio.sleep(2)

    async def _release(self,key):
        pod=self.leases.pop(key,None)
        if pod:
            await self.backend.delete(pod)
            with self.db() as db: db.execute('DELETE FROM occupied WHERE pod=?',(pod,))
        self.last_used.pop(key,None)

    async def acquire(self,key):
        if not self.enabled: raise HTTPException(503,'Sandbox isolation has not passed verification')
        self.waiting.add(key)
        try:
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                async with self.lock:
                    if key in self.leases:return self.leases[key]
                    if len(self.leases)<2:
                        pods=await self.backend.list()
                        free=[p for p in pods if p['ready'] and not p['deleting'] and p['name'] not in self.leases.values()]
                        if free:
                            pod=free[0]['name']
                            # Persist ownership before handing any user bytes to a Pod.
                            with self.db() as db: db.execute('INSERT INTO occupied VALUES(?,?)',(pod,key))
                            self.leases[key]=pod;self.last_used[key]=time.monotonic()
                            return pod
                await asyncio.sleep(.25)
            raise HTTPException(503,'Sandbox queue timed out; both execution slots are occupied')
        finally:self.waiting.discard(key)

    async def virtual(self,request):
        async with self.sim_slots:
            proc=await asyncio.create_subprocess_exec('node','--max-old-space-size=192',self.worker,
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,
                env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/nonexistent'},start_new_session=True)
            try:
                out,err=await asyncio.wait_for(proc.communicate(json.dumps(request).encode()),15)
                if proc.returncode: raise RuntimeError('Virtual worker failed: '+err[-500:].decode(errors='replace'))
                return json.loads(out)
            finally:
                if proc.returncode is None:
                    import signal
                    os.killpg(proc.pid,signal.SIGKILL);await proc.wait()

    async def execute(self,key,req):
        validate(req.files)
        if req.cwd!='.':safe_name(req.cwd)
        if req.backend not in {'auto','sandbox'} or req.purpose not in {'general','test','build'}:
            raise HTTPException(422,'Invalid execution mode')
        lock=self.session_locks.setdefault(key,asyncio.Lock())
        if lock.locked():raise HTTPException(409,'Session already executing')
        async with lock:
            self.operations[key]=asyncio.current_task()
            try:
                saved=self.checkpoint(key)
                if saved['version']!=req.version:raise HTTPException(409,'Workspace version conflict')
                data=req.model_dump()
                result=None;reason='Explicit real execution requested'
                if req.backend=='auto' and req.purpose=='general':
                    result=await self.virtual(data)
                    reason=result.get('reason','')
                if result is None or result.get('needs_sandbox'):
                    pod=await self.acquire(key)
                    result=await self.backend.execute(pod,data)
                    result['sandbox_id']=pod;result['fallback_reason']=reason
                new_files=result.get('files',req.files)
                if req.readonly and fingerprint(new_files)!=fingerprint(req.files):
                    result.update(exit_code=1,stderr='Read-only policy rejected file modifications')
                # Only a fully successful command advances the checkpoint.
                if result.get('exit_code')!=0:new_files=req.files
                result['files']=new_files
                result['version']=self.save(key,req.version,new_files)
                result['operation_id']=req.operation_id
                self.last_used[key]=time.monotonic()
                return result
            except BaseException:
                async with self.lock:await self._release(key)
                raise
            finally:self.operations.pop(key,None)

    async def cancel(self,key):
        task=self.operations.get(key)
        if task:task.cancel();await asyncio.gather(task,return_exceptions=True)
        async with self.lock:await self._release(key)

    async def status(self,key):
        pods=await self.backend.list();occupied=set(self.leases.values())
        return {'enabled':self.enabled,'warm_target':2,'warm_ready':sum(p['ready'] and not p['deleting'] and p['name'] not in occupied for p in pods),
                'occupied':len(occupied),'total':len(pods),'queued':len(self.waiting),
                'sandbox_id':self.leases.get(key),'state':'queued' if key in self.waiting else 'running' if key in self.operations else 'leased' if key in self.leases else 'virtual',
                'version':self.checkpoint(key)['version']}


def create_service(manager=None):
    if manager is None:
        from .kubernetes import KubernetesBackend
        manager=ExecutionManager(Path('/data'),KubernetesBackend(),'/worker/worker.mjs',enabled=os.environ.get('SANDBOX_VERIFIED')=='true')
    @contextlib.asynccontextmanager
    async def lifespan(app):
        await manager.start()
        try:yield
        finally:await manager.close()
    app=FastAPI(lifespan=lifespan)
    def key(session,authorization):
        tokens=json.loads(Path(os.environ['LANE_TOKENS_FILE']).read_text())
        lane=next((k for k,v in tokens.items() if authorization=='Bearer '+v),None)
        if not lane:raise HTTPException(401,'Invalid lane identity')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',session):raise HTTPException(422,'Invalid session')
        return lane+'/'+session
    @app.get('/health')
    async def health():return {'ok':True}
    @app.post('/execute')
    async def execute(req:ExecuteRequest,authorization:str=Header(default='')):
        try:return await manager.execute(key(req.session_id,authorization),req)
        except asyncio.CancelledError:raise HTTPException(409,'Execution cancelled')
        except HTTPException:raise
        except (ValueError,RuntimeError) as e:raise HTTPException(422,str(e))
    @app.get('/sessions/{session}/status')
    async def status(session:str,authorization:str=Header(default='')):return await manager.status(key(session,authorization))
    @app.get('/sessions/{session}/checkpoint')
    async def checkpoint(session:str,authorization:str=Header(default='')):return manager.checkpoint(key(session,authorization))
    @app.put('/sessions/{session}/checkpoint')
    async def save_checkpoint(session:str,payload:dict,authorization:str=Header(default='')):
        k=key(session,authorization)
        lock=manager.session_locks.setdefault(k,asyncio.Lock())
        if lock.locked():raise HTTPException(409,'Session executing')
        async with lock:
            return {'version':manager.save(k,payload['version'],payload['files'])}
    @app.post('/sessions/{session}/cancel')
    async def cancel(session:str,authorization:str=Header(default='')):
        await manager.cancel(key(session,authorization));return {'cancelled':True}
    return app


def main():
    import uvicorn
    uvicorn.run(create_service(),host='0.0.0.0',port=8080)

if __name__=='__main__':main()

from __future__ import annotations
from urllib.parse import quote
import base64
import json
from pathlib import Path
from fastapi import HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from ..types import new_id
from ..execution.client import SessionWorkspace
from ..execution.files import safe_name


def install_delivery_routes(app,store,base,delivery):
    def require(sid):
        session=store.load(sid)
        if session is None:raise HTTPException(404,'Session not found')
        return session
    @app.get('/api/sessions/{sid}/references')
    async def references(sid:str):
        delivery.legacy(require(sid));return delivery.list(sid)
    @app.post('/api/sessions/{sid}/references')
    async def add_reference(sid:str,payload:dict):
        require(sid)
        try:
            ident=delivery.add(sid,payload.get('category','source'),'url',payload.get('title') or payload['url'],payload['url'],'user')
        except (ValueError,KeyError) as e:raise HTTPException(422,str(e))
        return {'id':ident}
    @app.delete('/api/sessions/{sid}/references/{ident}')
    async def hide_reference(sid:str,ident:str):
        require(sid);delivery.hide(sid,ident);return {'hidden':True}
    @app.post('/api/sessions/{sid}/files')
    async def upload(sid:str,category:str='source',file:UploadFile=File(...)):
        require(sid)
        if category not in {'source','output'}:raise HTTPException(422,'Invalid category')
        name=Path(file.filename or 'upload.bin').name
        try:safe_name(name)
        except ValueError as e:raise HTTPException(422,str(e))
        raw=await file.read(16*1024*1024+1)
        if len(raw)>16*1024*1024:raise HTTPException(413,'File exceeds 16 MiB')
        uid=new_id('file');dest=base/'attachments'/sid/uid/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
        location=f'/api/sessions/{sid}/files/{uid}/{quote(name,safe="")}'
        delivery.add(sid,category,'file',name,location,'user')
        return {'filename':name,'path':'inputs/'+uid+'_'+name,'size_bytes':len(raw),'download_url':location}
    @app.get('/api/sessions/{sid}/files/{uid}/{filename}')
    async def attachment(sid:str,uid:str,filename:str):
        require(sid)
        try:uid=safe_name(uid);filename=safe_name(filename)
        except ValueError:raise HTTPException(404)
        root=(base/'attachments'/sid).resolve();path=(root/uid/filename).resolve()
        if not path.is_relative_to(root) or not path.is_file():raise HTTPException(404)
        return FileResponse(path,filename=filename)
    @app.get('/api/sessions/{sid}/artifacts/{run_id}/{filename}')
    async def artifact(sid:str,run_id:str,filename:str):
        require(sid)
        root=(base/'artifacts'/sid).resolve();path=(root/run_id/filename).resolve()
        if not path.is_relative_to(root) or not path.is_file():raise HTTPException(404)
        return FileResponse(path,filename=filename)
    @app.get('/api/sessions/{sid}/workspace-file')
    async def workspace_file(sid:str,path:str):
        require(sid)
        root=(base/'workspaces'/sid/'files').resolve()
        try:target=(root/safe_name(path)).resolve()
        except ValueError:raise HTTPException(404)
        if not target.is_relative_to(root) or not target.is_file():raise HTTPException(404)
        return FileResponse(target,filename=target.name)
    @app.get('/api/sessions/{sid}/sandbox')
    async def sandbox(sid:str):
        require(sid)
        if not app.state.execution_url:return {'enabled':False,'state':'not_configured','warm_target':2,'warm_ready':0,'occupied':0}
        ws=SessionWorkspace(base,sid,app.state.execution_url,app.state.execution_token,delivery,'')
        try:return await ws.status()
        except Exception:return {'enabled':False,'state':'unavailable','warm_target':2,'warm_ready':0,'occupied':0}
